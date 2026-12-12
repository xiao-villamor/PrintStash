//! Frame boundaries and lifetime limits shared by the vault and the lab.
use std::{fs, io::Write, path::Path, time::Duration};

use anyhow::{Result, ensure};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use futures_util::{SinkExt, StreamExt};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::{
    io::{AsyncRead, AsyncWrite},
    net::TcpStream,
    time::timeout,
};
use tokio_util::codec::LengthDelimitedCodec;

use crate::{Identity, dial};

pub const VERSION: u32 = 1;
pub const FRAME: usize = 1024 * 1024;
pub const BLOCK: usize = 96 * 1024;
pub const TIMEOUT: Duration = Duration::from_secs(30);

pub trait Socket: AsyncRead + AsyncWrite + Unpin + Send {}
impl<T: AsyncRead + AsyncWrite + Unpin + Send> Socket for T {}

pub struct Link(tokio_util::codec::Framed<Box<dyn Socket>, LengthDelimitedCodec>);

impl Link {
    pub fn new(socket: impl Socket + 'static) -> Self {
        Self(
            LengthDelimitedCodec::builder()
                .max_frame_length(FRAME)
                .new_framed(Box::new(socket)),
        )
    }
    pub async fn send(&mut self, message: impl Serialize) -> Result<()> {
        let bytes = serde_json::to_vec(&message)?;
        ensure!(bytes.len() <= FRAME, "frame too large");
        timeout(TIMEOUT, self.0.send(bytes::Bytes::from(bytes))).await??;
        Ok(())
    }
    pub async fn read<T: DeserializeOwned>(&mut self) -> Result<T> {
        let bytes = self
            .0
            .next()
            .await
            .ok_or_else(|| anyhow::anyhow!("link closed"))??;
        Ok(serde_json::from_slice(&bytes)?)
    }
}

#[derive(Serialize, Deserialize, Clone)]
#[serde(rename_all = "snake_case")]
pub enum Route {
    Relay(String),
    Direct(String),
}

impl Route {
    pub async fn open(&self, id: &Identity) -> Result<Box<dyn Socket>> {
        match self {
            Self::Relay(addr) => Ok(Box::new(dial(id, addr).await?)),
            Self::Direct(addr) => {
                let tcp = TcpStream::connect(addr).await?;
                tcp.set_nodelay(true)?;
                Ok(Box::new(tcp))
            }
        }
    }
}

pub fn now() -> i64 {
    time::OffsetDateTime::now_utc().unix_timestamp()
}
pub fn sha(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}
pub fn encode(bytes: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(bytes)
}
pub fn decode(text: &str) -> Result<Vec<u8>> {
    Ok(URL_SAFE_NO_PAD.decode(text)?)
}

pub fn save(path: &Path, value: &impl Serialize) -> Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| anyhow::anyhow!("invalid state directory"))?;
    let mut file = tempfile::NamedTempFile::new_in(parent)?;
    serde_json::to_writer(&mut file, value)?;
    file.flush()?;
    file.as_file().sync_all()?;
    file.persist(path)?;
    #[cfg(unix)]
    fs::File::open(parent)?.sync_all()?;
    Ok(())
}

pub fn private(path: &Path) -> Result<()> {
    let meta = path.symlink_metadata()?;
    ensure!(!meta.is_symlink(), "private path cannot be a symbolic link");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        ensure!(
            meta.permissions().mode() & 0o077 == 0,
            "private path is accessible to other users"
        );
    }
    Ok(())
}

pub fn lock(dir: &Path) -> Result<fs::File> {
    private(dir)?;
    let file = fs::File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .open(dir.join("service.lock"))?;
    file.try_lock()
        .map_err(|_| anyhow::anyhow!("service already running"))?;
    Ok(file)
}

pub fn success(data: Value) -> Value {
    json!({"ok":true,"data":data})
}
pub fn error(code: &str) -> Value {
    json!({"ok":false,"error":code})
}

#[derive(Serialize, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub struct Printer {
    pub id: String,
    pub name: String,
    pub provider: String,
    pub generation: String,
    pub upload: bool,
    pub start: bool,
}

pub fn identifier(text: &str) -> bool {
    (1..=64).contains(&text.len())
        && text
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
}

impl Printer {
    pub fn valid(&self) -> bool {
        identifier(&self.id)
            && !self.name.trim().is_empty()
            && self.name.len() <= 128
            && !self.name.chars().any(char::is_control)
            && matches!(self.provider.as_str(), "moonraker" | "bambu_lan")
            && (!self.start || self.upload)
            && self.generation.len() == 64
            && self.generation.bytes().all(|c| c.is_ascii_hexdigit())
    }
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Hello {
    Enroll {
        version: u32,
        csr: String,
    },
    Session {
        version: u32,
        printers: Vec<Printer>,
        csr: String,
    },
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Welcome {
    pub version: u32,
    pub cert: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Admission {
    Revoked,
    #[serde(untagged)]
    Approved(Welcome),
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Packet {
    pub seq: u64,
    pub body: Value,
}

pub async fn backoff(attempt: &mut u32) {
    let cap = (1_u64 << (*attempt).min(5)).min(30) * 1000;
    *attempt = attempt.saturating_add(1);
    let mut entropy = [0; 4];
    let _ = getrandom::fill(&mut entropy);
    tokio::time::sleep(Duration::from_millis(
        250 + u32::from_ne_bytes(entropy) as u64 % (cap - 249),
    ))
    .await;
}
