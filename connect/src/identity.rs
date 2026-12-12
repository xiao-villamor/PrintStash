use std::{
    fs::{self, DirBuilder, OpenOptions},
    io::Write,
    path::Path,
    sync::Arc,
};

use anyhow::Result;
use rcgen::{
    BasicConstraints, CertificateParams, DnType, ExtendedKeyUsagePurpose, IsCa, Issuer, KeyPair,
    KeyUsagePurpose,
};
use time::{Duration, OffsetDateTime};
use tokio_rustls::{
    TlsAcceptor, TlsConnector,
    rustls::{
        ClientConfig, RootCertStore, ServerConfig,
        client::Resumption,
        crypto::aws_lc_rs::default_provider,
        pki_types::{CertificateDer, PrivatePkcs8KeyDer},
        server::WebPkiClientVerifier,
        version::TLS13,
    },
};

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Role {
    Relay,
    Gateway,
    Agent,
}

impl Role {
    fn name(self) -> &'static str {
        match self {
            Self::Relay => "relay",
            Self::Gateway => "gateway",
            Self::Agent => "agent",
        }
    }
}

pub fn private_dir(path: &Path) -> Result<()> {
    let builder = &mut DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)?;
    Ok(())
}

const KEY: &str = "identity.connect-key";

pub fn provision(path: &Path) -> Result<()> {
    create(path, false)
}

pub fn create(path: &Path, service: bool) -> Result<()> {
    private_dir(path)?;
    let now = OffsetDateTime::now_utc();
    let mut ca = CertificateParams::new(vec![])?;
    ca.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
    ca.key_usages = vec![KeyUsagePurpose::KeyCertSign];
    ca.not_before = now - Duration::minutes(5);
    ca.not_after = now + Duration::days(if service { 1825 } else { 1 });
    let key = KeyPair::generate()?;
    let root = ca.self_signed(&key)?;
    write_roles(path, root.der(), key, service)
}

/// Rotate both server keypairs into a fresh tree. Preserve the active grant
/// under the original CA so no lab key ever has to leave the device.
#[cfg(unix)]
pub fn rotate(gateway: &Path, destination: &Path) -> Result<()> {
    let _guard = crate::link::lock(gateway)?;
    let ca = CertificateDer::from(fs::read(gateway.join("ca.der"))?);
    let key = KeyPair::try_from(fs::read(gateway.join("issuer.connect-key"))?.as_slice())?;
    private_dir(destination)?;
    write_roles(destination, &ca, key, true)?;
    for file in ["route.json", "grant.json"] {
        fs::copy(gateway.join(file), destination.join("gateway").join(file))?;
    }
    Ok(())
}

fn write_roles(path: &Path, root: &CertificateDer<'_>, key: KeyPair, service: bool) -> Result<()> {
    let roles: &[Role] = if service {
        &[Role::Relay, Role::Gateway]
    } else {
        &[Role::Relay, Role::Gateway, Role::Agent]
    };
    for role in roles {
        private_dir(&path.join(role.name()))?;
        fs::write(path.join(role.name()).join("ca.der"), root)?;
    }
    // A diagnostic site has no issuer after bootstrap. Only the service
    // gateway can sign new clients. A relay compromise cannot issue grants.
    if service {
        write_key(&path.join("gateway/issuer.connect-key"), &key)?;
        fs::write(path.join("relay/service"), b"1")?;
    }
    let issuer = Issuer::from_ca_cert_der(root, key)?;
    for role in roles {
        let params = leaf(
            *role,
            if service {
                Duration::days(365)
            } else {
                Duration::days(1)
            },
        )?;
        let key = KeyPair::generate()?;
        let cert = params.signed_by(&key, &issuer)?;
        write_key(&path.join(role.name()).join(KEY), &key)?;
        for recipient in roles {
            let file = format!("{}.der", role.name());
            fs::write(path.join(recipient.name()).join(file), cert.der())?;
        }
    }
    Ok(())
}

pub fn write_key(path: &Path, key: &KeyPair) -> Result<()> {
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.write(true).create_new(true).open(path)?;
    file.write_all(&key.serialize_der())?;
    file.sync_all()?;
    Ok(())
}

pub fn leaf(role: Role, life: Duration) -> Result<CertificateParams> {
    let name = format!("{}.connect.invalid", role.name());
    let mut params = CertificateParams::new(vec![name.clone()])?;
    params.distinguished_name.push(DnType::CommonName, name);
    let now = OffsetDateTime::now_utc();
    params.not_before = now - Duration::minutes(5);
    params.not_after = now + life;
    params.key_usages = vec![KeyUsagePurpose::DigitalSignature];
    if role != Role::Agent {
        params
            .extended_key_usages
            .push(ExtendedKeyUsagePurpose::ServerAuth);
    }
    if role != Role::Relay {
        params
            .extended_key_usages
            .push(ExtendedKeyUsagePurpose::ClientAuth);
    }
    Ok(params)
}

pub struct Identity {
    roots: RootCertStore,
    cert: CertificateDer<'static>,
    key: PrivatePkcs8KeyDer<'static>,
    peers: Peers,
}

enum Peers {
    Client,
    Probe {
        gateway: CertificateDer<'static>,
        agent: CertificateDer<'static>,
    },
    Site {
        gateway: CertificateDer<'static>,
    },
}

impl Identity {
    pub fn load(path: &Path, role: Role) -> Result<Self> {
        crate::link::private(path)?;
        crate::link::private(&path.join(KEY))?;
        let read = |file: &str| fs::read(path.join(file)).map(CertificateDer::from);
        let mut roots = RootCertStore::empty();
        roots.add(read("ca.der")?)?;
        Ok(Self {
            roots,
            cert: read(&format!("{}.der", role.name()))?,
            key: fs::read(path.join(KEY))?.into(),
            peers: if (role == Role::Relay && path.join("service").try_exists()?)
                || (role == Role::Gateway && path.join("issuer.connect-key").try_exists()?)
            {
                Peers::Site {
                    gateway: read("gateway.der")?,
                }
            } else {
                Peers::Probe {
                    gateway: read("gateway.der")?,
                    agent: read("agent.der")?,
                }
            },
        })
    }

    pub fn device(ca: Vec<u8>, cert: Vec<u8>, key: Vec<u8>) -> Result<Self> {
        let mut roots = RootCertStore::empty();
        roots.add(ca.into())?;
        Ok(Self {
            roots,
            cert: cert.into(),
            key: key.into(),
            peers: Peers::Client,
        })
    }

    pub fn service(&self) -> bool {
        matches!(self.peers, Peers::Site { .. })
    }

    pub fn client(&self) -> Result<TlsConnector> {
        let mut config = ClientConfig::builder_with_provider(default_provider().into())
            .with_protocol_versions(&[&TLS13])?
            .with_root_certificates(self.roots.clone())
            .with_client_auth_cert(vec![self.cert.clone()], self.key.clone_key().into())?;
        config.resumption = Resumption::disabled();
        Ok(TlsConnector::from(Arc::new(config)))
    }

    pub fn server(&self) -> Result<TlsAcceptor> {
        let provider = Arc::new(default_provider());
        let verifier = WebPkiClientVerifier::builder_with_provider(
            Arc::new(self.roots.clone()),
            provider.clone(),
        )
        .build()?;
        let mut config = ServerConfig::builder_with_provider(provider)
            .with_protocol_versions(&[&TLS13])?
            .with_client_cert_verifier(verifier)
            .with_single_cert(vec![self.cert.clone()], self.key.clone_key().into())?;
        config.send_tls13_tickets = 0;
        Ok(TlsAcceptor::from(Arc::new(config)))
    }

    // Only inspect certificates after rustls has verified the chain and proof of possession.
    pub fn peer(&self, chain: Option<&[CertificateDer<'_>]>) -> Result<Role> {
        let Some(leaf) = chain.and_then(|certs| certs.first()) else {
            anyhow::bail!("missing peer identity")
        };
        match &self.peers {
            Peers::Probe { gateway, .. } | Peers::Site { gateway } if gateway == leaf => {
                Ok(Role::Gateway)
            }
            Peers::Probe { agent, .. } if agent == leaf => Ok(Role::Agent),
            // The CA only signs agents as other clients. Verify the role
            // explicitly too, including after a gateway rotation.
            Peers::Site { .. } => {
                let (_, cert) = x509_parser::parse_x509_certificate(leaf)
                    .map_err(|_| anyhow::anyhow!("invalid peer certificate"))?;
                if let Some(names) = cert.subject_alternative_name()?
                    && matches!(
                        names.value.general_names.as_slice(),
                        [x509_parser::extensions::GeneralName::DNSName(
                            "agent.connect.invalid"
                        )]
                    )
                {
                    return Ok(Role::Agent);
                }
                anyhow::bail!("unexpected client purpose")
            }
            _ => anyhow::bail!("unexpected peer identity"),
        }
    }
}
