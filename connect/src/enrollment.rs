//! Single-use enrollment and device-certificate renewal. The device private
//! key is generated at the lab and only a signed CSR crosses the connection.
use std::{
    fs,
    path::{Path, PathBuf},
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use rcgen::{CertificateParams, KeyPair, PublicKeyData};
use serde::{Deserialize, Serialize};
use tokio::time::timeout;
use zeroize::Zeroizing;

use crate::{
    identity::{self, Identity},
    link::*,
};

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Credentials {
    pub route: Route,
    pub ca: String,
    pub cert: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Invitation {
    pub credentials: Credentials,
    pub key: String,
    pub expires: i64,
    pub version: u32,
}

pub struct Device {
    pub path: PathBuf,
    pub credentials: Credentials,
    key: KeyPair,
}

impl Device {
    pub fn load(path: &Path) -> Result<Self> {
        private(&path.join("device.connect-key"))?;
        let credentials = serde_json::from_slice(&fs::read(path.join("device.json"))?)?;
        Ok(Self {
            path: path.into(),
            credentials,
            key: KeyPair::try_from(fs::read(path.join("device.connect-key"))?.as_slice())?,
        })
    }

    pub fn fingerprint(&self) -> String {
        sha(&self.key.subject_public_key_info())
    }

    pub fn identity(&self) -> Result<Identity> {
        Identity::device(
            decode(&self.credentials.ca)?,
            decode(&self.credentials.cert)?,
            self.key.serialize_der(),
        )
    }

    pub fn csr(&self) -> Result<String> {
        let request = CertificateParams::new(vec![])?.serialize_request(&self.key)?;
        Ok(encode(request.der()))
    }

    pub fn accept(&mut self, cert: String) -> Result<()> {
        self.credentials.cert = cert;
        // Reject a certificate for any key other than the one generated here.
        self.identity()?.client()?;
        save(&self.path.join("device.json"), &self.credentials)
    }
}

pub async fn connect(id: &Identity, route: &Route) -> Result<Link> {
    let stream = route.open(id).await?;
    let tls = id
        .client()?
        .connect("gateway.connect.invalid".try_into()?, stream)
        .await?;
    Ok(Link::new(tls))
}

pub async fn pair(path: &Path, invitation: &str) -> Result<()> {
    ensure!(invitation.len() <= 16384, "invitation too long");
    let bytes = Zeroizing::new(decode(invitation)?);
    let invite: Invitation = serde_json::from_slice(&bytes).context("invalid invitation")?;
    ensure!(
        invite.version == VERSION && invite.expires > now() && invite.expires <= now() + 660,
        "invitation expired or invalid clock"
    );
    if !path.try_exists()? {
        identity::private_dir(path)?;
    }
    let _guard = lock(path)?;
    ensure!(!path.join("device.json").try_exists()?, "already paired");
    let key_file = path.join("device.connect-key");
    if !key_file.try_exists()? {
        identity::write_key(&key_file, &KeyPair::generate()?)?;
    }
    private(&key_file)?;
    let mut device = Device {
        path: path.into(),
        credentials: invite.credentials,
        key: KeyPair::try_from(fs::read(key_file)?.as_slice())?,
    };
    let id = Identity::device(
        decode(&device.credentials.ca)?,
        decode(&device.credentials.cert)?,
        decode(&invite.key)?,
    )?;
    println!(
        "Confirm this device fingerprint in PrintStash: {}",
        device.fingerprint()
    );
    let mut link = timeout(TIMEOUT, connect(&id, &device.credentials.route)).await??;
    link.send(Hello::Enroll {
        version: VERSION,
        csr: device.csr()?,
    })
    .await?;
    let reply: Welcome = timeout(Duration::from_secs(600), link.read()).await??;
    ensure!(reply.version == VERSION, "incompatible gateway");
    crate::lab::initialize(path)?;
    device.accept(reply.cert.context("approval missing")?)?;
    println!("Paired");
    Ok(())
}

#[cfg(unix)]
pub mod authority {
    use super::*;
    use crate::identity::Role;
    use rcgen::{CertificateSigningRequestParams, Issuer};
    use serde_json::{Value, json};
    use tokio_rustls::rustls::pki_types::CertificateDer;

    #[derive(Serialize, Deserialize, Clone)]
    pub enum Grant {
        Unpaired,
        Invited {
            ticket: String,
            expires: i64,
        },
        Pending {
            ticket: String,
            expires: i64,
            fingerprint: String,
        },
        Active {
            fingerprint: String,
            ticket: String,
            expires: i64,
        },
        Revoked {
            fingerprint: String,
        },
    }

    impl Grant {
        pub fn live(&self, at: i64) -> bool {
            match self {
                Self::Invited { expires, .. } | Self::Pending { expires, .. } => *expires > at,
                _ => true,
            }
        }

        pub fn active(&self, key: &str) -> bool {
            matches!(self, Self::Active{fingerprint,..} if fingerprint == key)
        }
    }

    pub struct Authority {
        path: PathBuf,
        issuer: Issuer<'static, KeyPair>,
        ca: String,
        pub route: Route,
        pub grant: Grant,
    }

    impl Authority {
        pub fn load(path: &Path) -> Result<Self> {
            let ca = CertificateDer::from(fs::read(path.join("ca.der"))?);
            let signer = KeyPair::try_from(fs::read(path.join("issuer.connect-key"))?.as_slice())?;
            let issuer = Issuer::from_ca_cert_der(&ca, signer)?;
            Ok(Self {
                path: path.into(),
                issuer,
                ca: encode(&ca),
                route: serde_json::from_slice(&fs::read(path.join("route.json"))?)?,
                grant: serde_json::from_slice(&fs::read(path.join("grant.json"))?)?,
            })
        }

        fn replace(&mut self, next: Grant) -> Result<()> {
            save(&self.path.join("grant.json"), &next)?;
            self.grant = next;
            Ok(())
        }

        pub fn invite(&mut self) -> Result<Value> {
            ensure!(
                !matches!(self.grant, Grant::Active { .. }),
                "revoke before replacing"
            );
            let expires = now() + 600;
            let key = KeyPair::generate()?;
            let cert = identity::leaf(Role::Agent, time::Duration::minutes(10))?
                .signed_by(&key, &self.issuer)?;
            let invitation = Invitation {
                version: VERSION,
                expires,
                key: encode(&key.serialize_der()),
                credentials: Credentials {
                    route: self.route.clone(),
                    ca: self.ca.clone(),
                    cert: encode(cert.der()),
                },
            };
            self.replace(Grant::Invited {
                ticket: sha(cert.der()),
                expires,
            })?;
            Ok(json!({"invitation":encode(&serde_json::to_vec(&invitation)?)}))
        }

        pub fn claim(&mut self, cert: &[u8], fingerprint: &str) -> Result<Option<i64>> {
            let ticket = sha(cert);
            ensure!(self.grant.live(now()), "invitation expired");
            let expires = match &self.grant {
                // The gateway can crash or disconnect after approval but before
                // the lab receives its certificate. Only that exact, signed CSR
                // key can finish enrollment with the unexpired original ticket.
                Grant::Active {
                    ticket: t,
                    expires,
                    fingerprint: f,
                } if *expires > now() && t == &ticket && f == fingerprint => return Ok(None),
                Grant::Invited { ticket: t, expires } if t == &ticket => *expires,
                Grant::Pending {
                    ticket: t,
                    expires,
                    fingerprint: f,
                } if t == &ticket && f == fingerprint => *expires,
                _ => anyhow::bail!("invalid invitation"),
            };
            self.replace(Grant::Pending {
                ticket,
                expires,
                fingerprint: fingerprint.to_owned(),
            })?;
            Ok(Some(expires))
        }

        pub fn decide(&mut self, key: &str, approve: bool) -> Result<()> {
            let fingerprint = key.to_owned();
            let next = match &self.grant {
                Grant::Pending {
                    fingerprint: f,
                    ticket,
                    expires,
                } if f == key && *expires > now() && approve => Grant::Active {
                    fingerprint,
                    ticket: ticket.clone(),
                    expires: *expires,
                },
                Grant::Pending { fingerprint: f, .. }
                | Grant::Active { fingerprint: f, .. }
                | Grant::Revoked { fingerprint: f }
                    if f == key && !approve =>
                {
                    Grant::Revoked { fingerprint }
                }
                _ => anyhow::bail!("stale approval"),
            };
            self.replace(next)
        }

        pub fn sign(&self, request: &CertificateSigningRequestParams) -> Result<String> {
            ensure!(self.grant.active(&fingerprint(request)), "unapproved key");
            Ok(encode(request.signed_by(&self.issuer)?.der()))
        }
    }

    pub fn fingerprint(request: &CertificateSigningRequestParams) -> String {
        sha(&request.public_key.subject_public_key_info())
    }

    pub fn parse(csr: &str) -> Result<CertificateSigningRequestParams> {
        ensure!(csr.len() < 4096, "CSR too long");
        let mut request = CertificateSigningRequestParams::from_der(&decode(csr)?.into())?;
        // Never inherit a requested CA flag, SAN, lifetime or server purpose.
        request.params = identity::leaf(Role::Agent, time::Duration::days(30))?;
        Ok(request)
    }
}
