use std::{
    fs::{self, DirBuilder, OpenOptions},
    io::Write,
    path::Path,
    sync::Arc,
};

use anyhow::{Result, ensure};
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

fn private_dir(path: &Path) -> Result<()> {
    let mut builder = DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)?;
    Ok(())
}

const KEY: &str = "identity.connect-key";

// Offline bootstrap for a single probe site. The issuer key never leaves memory.
// Each role gets its own private key and the public identities it can expect.
pub fn provision(path: &Path) -> Result<()> {
    private_dir(path)?;
    let now = OffsetDateTime::now_utc();
    let mut ca = CertificateParams::new(vec![])?;
    ca.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
    ca.key_usages = vec![KeyUsagePurpose::KeyCertSign];
    ca.not_before = now - Duration::minutes(5);
    ca.not_after = now + Duration::days(1);
    let key = KeyPair::generate()?;
    let root = ca.self_signed(&key)?;
    let issuer = Issuer::new(ca, key);
    let roles = [Role::Relay, Role::Agent, Role::Gateway];
    for role in roles {
        private_dir(&path.join(role.name()))?;
        fs::write(path.join(role.name()).join("ca.der"), root.der())?;
    }

    for role in roles {
        let name = format!("{}.connect.invalid", role.name());
        let mut params = CertificateParams::new(vec![name.clone()])?;
        params.distinguished_name.push(DnType::CommonName, name);
        params.not_before = now - Duration::minutes(5);
        params.not_after = now + Duration::days(1);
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
        let key = KeyPair::generate()?;
        let cert = params.signed_by(&key, &issuer)?;
        let mut options = OpenOptions::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        options
            .write(true)
            .create_new(true)
            .open(path.join(role.name()).join(KEY))?
            .write_all(&key.serialize_der())?;
        for recipient in roles {
            let file = format!("{}.der", role.name());
            fs::write(path.join(recipient.name()).join(file), cert.der())?;
        }
    }
    Ok(())
}

pub struct Identity {
    roots: RootCertStore,
    cert: CertificateDer<'static>,
    key: PrivatePkcs8KeyDer<'static>,
    gateway: CertificateDer<'static>,
    agent: CertificateDer<'static>,
}

impl Identity {
    pub fn load(path: &Path, role: Role) -> Result<Self> {
        let read = |file: &str| fs::read(path.join(file)).map(CertificateDer::from);
        let mut roots = RootCertStore::empty();
        roots.add(read("ca.der")?)?;
        Ok(Self {
            roots,
            cert: read(&format!("{}.der", role.name()))?,
            key: fs::read(path.join(KEY))?.into(),
            gateway: read("gateway.der")?,
            agent: read("agent.der")?,
        })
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
        let leaf = chain.and_then(|certs| certs.first());
        if leaf == Some(&self.agent) {
            return Ok(Role::Agent);
        }
        ensure!(leaf == Some(&self.gateway), "unexpected peer identity");
        Ok(Role::Gateway)
    }
}
