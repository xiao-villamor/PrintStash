#[cfg(test)]
mod contracts;
mod feeds;
mod ftps;
mod mqtt;
mod tls;

use anyhow::{Result, ensure};
use serde::Deserialize;
use serde_json::Value;
use std::{net::IpAddr, path::PathBuf};
use tokio::fs::File;

pub(super) use mqtt::Prepared;

fn mqtt_port() -> u16 {
    8883
}
fn ftps_port() -> u16 {
    990
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    host: IpAddr,
    serial: String,
    access_code: String,
    ca_file: Option<PathBuf>,
    mqtt_sha256: Option<String>,
    ftps_sha256: Option<String>,
    #[serde(default = "mqtt_port")]
    mqtt_port: u16,
    #[serde(default = "ftps_port")]
    ftps_port: u16,
}

impl Config {
    pub fn validate(&self) -> Result<()> {
        ensure!(
            !self.host.is_unspecified()
                && !self.host.is_multicast()
                && self.mqtt_port > 0
                && self.ftps_port > 0
                && self.mqtt_port != self.ftps_port,
            "invalid Bambu endpoint"
        );
        ensure!(
            (8..=32).contains(&self.serial.len())
                && self
                    .serial
                    .bytes()
                    .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit()),
            "invalid printer serial"
        );
        ensure!(
            (8..=64).contains(&self.access_code.len())
                && self.access_code.bytes().all(|c| c.is_ascii_graphic()),
            "invalid access code"
        );
        let pin = |s: &str| s.len() == 64 && s.bytes().all(|c| c.is_ascii_hexdigit());
        match (&self.ca_file, &self.mqtt_sha256, &self.ftps_sha256) {
            (Some(path), None, None) if path.is_absolute() => Ok(()),
            (None, Some(mqtt), Some(ftps)) if pin(mqtt) && pin(ftps) => Ok(()),
            _ => anyhow::bail!(
                "provide an absolute CA path or two verified device certificate fingerprints"
            ),
        }
    }

    pub async fn status(&self) -> Result<Value> {
        let (_, report) = mqtt::Session::fresh(self).await?;
        mqtt::snapshot(&report, &self.serial)
    }

    pub async fn upload(&self, file: File, filename: &str, digest: &str) -> Result<()> {
        let mut session = ftps::Session::connect(self).await?;
        if session.exists(filename).await? {
            return session.verify(filename, digest).await;
        }
        session.publish(file, filename, digest).await
    }

    pub async fn prepare(
        &self,
        filename: &str,
        sha256: &str,
        plate: Option<u32>,
        subtask: Option<&str>,
        feeds: Option<&[super::Feed]>,
    ) -> Result<Prepared> {
        ftps::Session::connect(self)
            .await?
            .verify(filename, sha256)
            .await?;
        let (session, report) = mqtt::Session::fresh(self).await?;
        session.prepare(&report, filename, plate, subtask, feeds)
    }
}
