//! One local control socket per site. The remote connection never accepts a
//! request for the vault. Only replies to pending, session-local IDs transit it.
mod ipc;

use std::{
    collections::{HashMap, HashSet},
    path::Path,
    sync::Arc,
    time::Duration,
};

use crate::{
    enrollment::authority::*,
    identity::{self, Identity, Role},
    link::*,
};
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use tokio::{
    net::TcpListener,
    sync::{Mutex, mpsc, oneshot, watch},
    time::{Instant, timeout},
};
use x509_parser::parse_x509_certificate;

struct Call {
    request: Value,
    reply: oneshot::Sender<Value>,
}

struct Site {
    ca: Authority,
    change: watch::Sender<()>,
    printers: Vec<Printer>,
    session: Option<mpsc::Sender<Call>>,
}
type Shared = Arc<Mutex<Site>>;

impl Site {
    fn status(&self) -> Value {
        let (state, key) = match &self.ca.grant {
            Grant::Pending {
                fingerprint,
                expires,
                ..
            } if *expires > now() => ("pending", Some(fingerprint)),
            Grant::Active { fingerprint, .. } => (
                if self.session.is_some() {
                    "online"
                } else {
                    "offline"
                },
                Some(fingerprint),
            ),
            Grant::Revoked { fingerprint } => ("revoked", Some(fingerprint)),
            _ => ("unpaired", None),
        };
        json!({"state":state,"fingerprint":key,"printers":self.printers})
    }
}

pub fn setup(path: &Path, route: Route) -> Result<()> {
    identity::create(path, true)?;
    let dir = path.join("gateway");
    save(&dir.join("route.json"), &route)?;
    save(&dir.join("grant.json"), &Grant::Unpaired)
}

pub async fn serve(path: &Path, socket: &Path, listen: Option<std::net::SocketAddr>) -> Result<()> {
    let _guard = lock(path)?;
    let id = Identity::load(path, Role::Gateway)?;
    let ca = Authority::load(path)?;
    let route = ca.route.clone();
    ensure!(
        matches!(route, Route::Direct(_)) == listen.is_some(),
        "direct route requires --listen, relay route forbids it"
    );
    let listener = match listen {
        Some(addr) => Some(TcpListener::bind(addr).await?),
        None => None,
    };
    let site = Arc::new(Mutex::new(Site {
        ca,
        change: watch::channel(()).0,
        printers: Vec::new(),
        session: None,
    }));
    tokio::select! {
        result=ipc::serve(socket, site.clone())=>result,
        result=maintain(site.clone(), id, route, listener)=>result,
    }
}

async fn maintain(
    site: Shared,
    id: Identity,
    route: Route,
    listener: Option<TcpListener>,
) -> Result<()> {
    let mut retries = 0;
    let acceptor = id.server()?;
    loop {
        let opened = async {
            let stream: Box<dyn Socket> = match &listener {
                Some(listener) => Box::new(listener.accept().await?.0),
                None => route.open(&id).await?,
            };
            let tls = acceptor.accept(stream).await?;
            let peer = tls.get_ref().1.peer_certificates();
            ensure!(id.peer(peer)? == Role::Agent, "expected agent");
            let cert = peer
                .and_then(|c| c.first())
                .context("missing client")?
                .to_vec();
            let mut link = Link::new(tls);
            let hello = link.read::<Hello>().await?;
            Ok::<_, anyhow::Error>((link, cert, hello))
        };
        if let Ok(Ok((mut link, cert, hello))) = timeout(TIMEOUT, opened).await {
            retries = 0;
            let _ = match hello {
                Hello::Enroll {
                    version: VERSION,
                    csr,
                } => enroll(&site, &mut link, &cert, &csr).await,
                Hello::Session {
                    version: VERSION,
                    csr,
                    printers,
                } => session(&site, &mut link, &cert, &csr, printers).await,
                _ => Err(anyhow::anyhow!("incompatible agent")),
            };
            site.lock().await.session = None;
        } else if listener.is_none() {
            backoff(&mut retries).await;
        }
    }
}

async fn enroll(site: &Shared, link: &mut Link, cert: &[u8], csr: &str) -> Result<()> {
    let request = parse(csr)?;
    let key = fingerprint(&request);
    let (mut change, expires) = {
        let mut state = site.lock().await;
        let expires = state.ca.claim(cert, &key)?;
        (state.change.subscribe(), expires)
    };
    // A disconnected requester cannot hold the only site session until the
    // approval window closes. A retry must prove the same invitation and CSR.
    if let Some(expires) = expires {
        tokio::select! {
            result=change.changed()=>result?,
            _=tokio::time::sleep(Duration::from_secs((expires-now()).max(0) as u64))=>anyhow::bail!("expired"),
            _=link.read::<Value>()=>anyhow::bail!("enrollment interrupted"),
        }
    }
    let signed = site.lock().await.ca.sign(&request)?;
    link.send(Welcome {
        version: VERSION,
        cert: Some(signed),
    })
    .await
}

async fn session(
    site: &Shared,
    link: &mut Link,
    cert: &[u8],
    csr: &str,
    printers: Vec<Printer>,
) -> Result<()> {
    let (_, parsed) = parse_x509_certificate(cert).map_err(|_| anyhow::anyhow!("bad leaf"))?;
    let key = sha(parsed.public_key().raw);
    let request = parse(csr)?;
    ensure!(key == fingerprint(&request), "renewal key changed");
    let mut seen = HashSet::new();
    ensure!(
        printers.len() <= 256
            && printers
                .iter()
                .all(|p| p.valid() && seen.insert(p.id.clone())),
        "invalid inventory"
    );
    let (sender, receiver) = mpsc::channel(24);
    let (mut change, welcome) = {
        let mut state = site.lock().await;
        if !state.ca.grant.active(&key) {
            drop(state);
            // An authentic but revoked client should relinquish the single
            // relay slot instead of competing with its replacement forever.
            return link.send(Admission::Revoked).await;
        }
        let life = parsed.validity().not_after.timestamp() - now();
        let cert = if life < 15 * 86400 {
            Some(state.ca.sign(&request)?)
        } else {
            None
        };
        state.printers = printers;
        state.session = Some(sender);
        (
            state.change.subscribe(),
            Welcome {
                version: VERSION,
                cert,
            },
        )
    };
    link.send(Admission::Approved(welcome)).await?;
    tokio::select! {
        _=change.changed()=>Ok(()),
        result=pump(link,receiver)=>result,
    }
}

async fn pump(link: &mut Link, mut calls: mpsc::Receiver<Call>) -> Result<()> {
    let mut pending = HashMap::new();
    let mut seq = 0_u64;
    let mut tick = tokio::time::interval(Duration::from_secs(10));
    let mut last = Instant::now();
    loop {
        tokio::select! {
            _=tick.tick()=>{
                ensure!(last.elapsed() < TIMEOUT,"missed heartbeat");
                link.send(Packet{seq:0,body:Value::Null}).await?;
            }
            Some(call)=calls.recv()=>{
                if call.reply.is_closed() {continue;}
                if pending.len()>=32 {
                    let _=call.reply.send(error("connect_busy"));
                    continue;
                }
                seq+=1;
                pending.insert(seq, call.reply);
                link.send(Packet{seq,body:call.request}).await?;
            }
            response=link.read::<Packet>()=>{
                let response=response?;
                if response.seq==0 {last=Instant::now();continue;}
                let tx=pending.remove(&response.seq).context("unsolicited response")?;
                let _=tx.send(response.body);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rcgen::{CertificateParams, ExtendedKeyUsagePurpose, KeyPair, PublicKeyData};

    #[test]
    fn csr_cannot_request_gateway_identity() {
        let key = KeyPair::generate().unwrap();
        let server = identity::leaf(Role::Gateway, time::Duration::days(365)).unwrap();
        let csr = server.serialize_request(&key).unwrap();
        let issued = parse(&encode(csr.der())).unwrap();
        assert_eq!(
            issued.params.extended_key_usages,
            vec![ExtendedKeyUsagePurpose::ClientAuth]
        );
        assert!(matches!(issued.params.subject_alt_names.as_slice(),
            [rcgen::SanType::DnsName(name)] if name.as_str()=="agent.connect.invalid"));
        assert_eq!(fingerprint(&issued), sha(&key.subject_public_key_info()));
    }

    #[tokio::test]
    async fn short_lived_device_renews_on_reconnect() {
        let dir = tempfile::tempdir().unwrap();
        let site = dir.path().join("site");
        setup(&site, Route::Direct("127.0.0.1:1".into())).unwrap();
        let mut ca = Authority::load(&site.join("gateway")).unwrap();
        let key = KeyPair::generate().unwrap();
        let csr = CertificateParams::new(vec![])
            .unwrap()
            .serialize_request(&key)
            .unwrap();
        let csr = encode(csr.der());
        let mut request = parse(&csr).unwrap();
        ca.grant = Grant::Active {
            fingerprint: fingerprint(&request),
            ticket: String::new(),
            expires: 0,
        };
        request.params.not_after = time::OffsetDateTime::now_utc() + time::Duration::days(1);
        let short = decode(&ca.sign(&request).unwrap()).unwrap();
        let shared = Arc::new(Mutex::new(Site {
            ca,
            change: watch::channel(()).0,
            printers: vec![],
            session: None,
        }));
        let (a, b) = tokio::io::duplex(8192);
        let mut gateway = Link::new(a);
        let mut client = Link::new(b);
        let reply = async {
            let Admission::Approved(welcome) = client.read::<Admission>().await.unwrap() else {
                panic!("grant refused")
            };
            let der = decode(&welcome.cert.unwrap()).unwrap();
            let (_, cert) = parse_x509_certificate(&der).unwrap();
            assert!(cert.validity().not_after.timestamp() > now() + 29 * 86400);
            assert_eq!(sha(cert.public_key().raw), fingerprint(&request));
            shared.lock().await.change.send_replace(());
        };
        let (result, ()) =
            tokio::join!(session(&shared, &mut gateway, &short, &csr, vec![]), reply);
        result.unwrap();
    }
}
