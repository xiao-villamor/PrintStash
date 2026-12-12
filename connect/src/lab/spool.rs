use std::{
    io::ErrorKind,
    path::{Path, PathBuf},
    time::Duration,
};

use anyhow::{Result, ensure};
use sha2::{Digest, Sha256};
use tokio::{
    fs,
    io::{AsyncReadExt, AsyncWriteExt},
    time::Instant,
};

use super::Manifest;
use crate::link::{BLOCK, save};

/// One private file per lab bounds disk use independently of printer count.
/// A manifest change discards the old partial *before* claiming its filename.
pub struct Spool {
    pub file: PathBuf,
    manifest: PathBuf,
    last: Option<Instant>,
    verified: bool,
}

impl Spool {
    pub fn new(path: &Path) -> Self {
        Self {
            file: path.join("transfer.part"),
            manifest: path.join("transfer.json"),
            last: None,
            verified: false,
        }
    }

    async fn matches(&self, manifest: &Manifest) -> Result<bool> {
        match fs::read(&self.manifest).await {
            Ok(raw) => Ok(serde_json::from_slice::<Manifest>(&raw)? == *manifest),
            Err(e) if e.kind() == ErrorKind::NotFound => Ok(false),
            Err(e) => Err(e.into()),
        }
    }

    pub async fn begin(&mut self, manifest: &Manifest) -> Result<u64> {
        let same = self.matches(manifest).await?;
        if !same {
            ensure!(
                self.last
                    .is_none_or(|t| t.elapsed() > Duration::from_secs(60)),
                "transfer in progress"
            );
            self.clear().await?;
            save(&self.manifest, manifest)?;
        }
        let file = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.file)
            .await?;
        let size = file.metadata().await?.len();
        ensure!(size <= manifest.size, "oversized partial");
        // Leave headroom for the receipt journal even at the transfer limit.
        ensure!(
            has_space(fs2::available_space(&self.file)?, manifest.size - size),
            "insufficient staging space"
        );
        self.verified = false;
        self.last = Some(Instant::now());
        Ok(size)
    }

    pub async fn block(&mut self, m: &Manifest, offset: u64, bytes: &[u8]) -> Result<()> {
        ensure!(!self.verified && self.matches(m).await?, "wrong transfer");
        ensure!(
            !bytes.is_empty()
                && bytes.len() <= BLOCK
                && offset <= m.size
                && bytes.len() as u64 <= m.size - offset,
            "bad chunk"
        );
        let mut file = fs::OpenOptions::new().append(true).open(&self.file).await?;
        ensure!(file.metadata().await?.len() == offset, "incorrect offset");
        file.write_all(bytes).await?;
        file.flush().await?;
        self.last = Some(Instant::now());
        Ok(())
    }

    pub async fn stage(&mut self, m: &Manifest) -> Result<()> {
        ensure!(self.matches(m).await?, "wrong transfer");
        let mut file = fs::File::open(&self.file).await?;
        ensure!(file.metadata().await?.len() == m.size, "wrong size");
        let mut hash = Sha256::new();
        let mut buf = vec![0; BLOCK];
        loop {
            let count = file.read(&mut buf).await?;
            if count == 0 {
                break;
            }
            hash.update(&buf[..count]);
        }
        drop(file);
        if format!("{:x}", hash.finalize()) != m.sha256 {
            self.clear().await?;
            anyhow::bail!("digest mismatch");
        }
        self.verified = true;
        self.last = Some(Instant::now());
        Ok(())
    }

    pub async fn ready(&self, m: &Manifest) -> Result<bool> {
        Ok(self.verified && self.matches(m).await?)
    }

    pub async fn expire(&mut self) -> Result<()> {
        if let Ok(file) = fs::metadata(&self.file).await
            && file
                .modified()?
                .elapsed()
                .is_ok_and(|age| age > Duration::from_secs(3600))
        {
            self.clear().await?;
        }
        Ok(())
    }

    pub async fn clear(&mut self) -> Result<()> {
        for path in [&self.file, &self.manifest] {
            if let Err(e) = fs::remove_file(path).await
                && e.kind() != ErrorKind::NotFound
            {
                return Err(e.into());
            }
        }
        self.last = None;
        self.verified = false;
        Ok(())
    }
}

fn has_space(available: u64, remaining: u64) -> bool {
    available.saturating_sub(remaining) >= 32 * 1024 * 1024
}

#[test]
fn journal_reserve() {
    assert!(!has_space(32 * 1024 * 1024, 1));
    assert!(has_space(32 * 1024 * 1024 + 1, 1));
}
