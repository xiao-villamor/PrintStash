//! Native printer protocols. The peer only supplies a filename and receipt.
//! Endpoints and trust material are configured exclusively at the lab.
mod bambu;
mod moonraker;

#[cfg(test)]
mod tests;

use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{path::Path, time::Duration};
use tokio::time::timeout;

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Feed {
    pub slot: i32,
    pub material: String,
    pub color: String,
}

#[derive(Clone, Deserialize)]
#[serde(tag = "provider", rename_all = "snake_case")]
pub enum Driver {
    Moonraker(moonraker::Config),
    BambuLan(bambu::Config),
}

const READ: Duration = Duration::from_secs(10);
const TRANSFER: Duration = Duration::from_secs(120);
const MAX_FILE: u64 = 4 * 1024 * 1024 * 1024;

/// No start command could have reached the printer. Once submission begins,
/// every other failure, including a dropped reply, is an uncertain outcome.
#[derive(Debug)]
pub struct StartRefused;

impl std::fmt::Display for StartRefused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("start refused before submission")
    }
}

impl std::error::Error for StartRefused {}

impl Driver {
    pub fn provider(&self) -> &'static str {
        match self {
            Self::Moonraker(_) => "moonraker",
            Self::BambuLan(_) => "bambu_lan",
        }
    }

    pub fn validate(&self) -> Result<()> {
        match self {
            Self::Moonraker(config) => config.validate(),
            Self::BambuLan(config) => config.validate(),
        }
    }

    pub async fn status(&self) -> Result<Value> {
        timeout(READ, async {
            match self {
                Self::Moonraker(config) => config.status().await,
                Self::BambuLan(config) => config.status().await,
            }
        })
        .await?
    }

    fn validate_file(&self, name: &str, digest: &str) -> Result<()> {
        ensure!(
            !name.starts_with('.')
                && name.len() <= 160
                && name
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
                && (name.ends_with(".gcode")
                    || (matches!(self, Self::BambuLan(_)) && name.ends_with(".3mf"))),
            "unsupported filename"
        );
        ensure!(
            digest.len() == 64 && digest.bytes().all(|c| c.is_ascii_hexdigit()),
            "invalid digest"
        );
        Ok(())
    }

    pub async fn upload(&self, path: &Path, filename: &str, sha256: &str) -> Result<()> {
        self.validate_file(filename, sha256)?;
        timeout(TRANSFER, async {
            let file = tokio::fs::File::open(path).await?;
            let metadata = file.metadata().await?;
            ensure!(
                metadata.is_file() && (1..=MAX_FILE).contains(&metadata.len()),
                "invalid stage"
            );
            match self {
                Self::Moonraker(config) => config.upload(file, filename, sha256).await,
                Self::BambuLan(config) => config.upload(file, filename, sha256).await,
            }
        })
        .await?
    }

    pub async fn start(
        &self,
        filename: &str,
        sha256: &str,
        plate: Option<u32>,
        subtask: Option<&str>,
        feeds: Option<&[Feed]>,
        expires_at: i64,
    ) -> Result<()> {
        let prepare = async {
            self.validate_file(filename, sha256)?;
            ensure!(
                time::OffsetDateTime::now_utc().unix_timestamp() < expires_at,
                "expired"
            );
            match self {
                Self::Moonraker(config) => {
                    ensure!(
                        plate.is_none() && subtask.is_none() && feeds.is_none(),
                        "unsupported mapping"
                    );
                    Ok(Start::Moonraker(Box::new(
                        config.prepare(filename, sha256).await?,
                    )))
                }
                Self::BambuLan(config) => Ok(Start::Bambu(Box::new(
                    config
                        .prepare(filename, sha256, plate, subtask, feeds)
                        .await?,
                ))),
            }
        };
        let request = timeout(TRANSFER, prepare)
            .await
            .map_err(|_| StartRefused)?
            .map_err(|_: anyhow::Error| StartRefused)?;
        if time::OffsetDateTime::now_utc().unix_timestamp() >= expires_at {
            return Err(StartRefused.into());
        }
        timeout(READ, async {
            match request {
                Start::Moonraker(request) => moonraker::submit(*request).await,
                Start::Bambu(request) => request.submit().await,
            }
        })
        .await?
    }
}

enum Start {
    Moonraker(Box<reqwest::RequestBuilder>),
    Bambu(Box<bambu::Prepared>),
}
