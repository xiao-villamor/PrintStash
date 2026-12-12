use std::path::PathBuf;

use anyhow::{Context, Result, ensure};
use reqwest::{Client, RequestBuilder, Response, StatusCode, Url, multipart, redirect, retry};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::fs::File;

use super::{MAX_FILE, READ, TRANSFER};

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    base_url: String,
    api_key: Option<String>,
    ca_file: Option<PathBuf>,
}

impl Config {
    pub fn validate(&self) -> Result<()> {
        let url = Url::parse(&self.base_url)?;
        ensure!(
            matches!(url.scheme(), "http" | "https")
                && url.has_host()
                && url.username().is_empty()
                && url.password().is_none()
                && url.path() == "/"
                && url.query().is_none()
                && url.fragment().is_none()
                && url.port() != Some(0),
            "invalid Moonraker origin"
        );
        if let Some(path) = &self.ca_file {
            ensure!(
                path.is_absolute() && url.scheme() == "https",
                "invalid Moonraker CA"
            );
        }
        if let Some(key) = &self.api_key {
            let loopback = url
                .host_str()
                .and_then(|host| {
                    host.trim_matches(['[', ']'])
                        .parse::<std::net::IpAddr>()
                        .ok()
                })
                .is_some_and(|ip| ip.is_loopback());
            ensure!(
                url.scheme() == "https" || loopback,
                "Moonraker keys require HTTPS outside loopback"
            );
            ensure!(
                !key.is_empty() && key.len() <= 512 && key.bytes().all(|c| c.is_ascii_graphic()),
                "invalid Moonraker key"
            );
        }
        Ok(())
    }

    async fn client(&self) -> Result<Client> {
        let mut builder = Client::builder()
            .no_proxy()
            .redirect(redirect::Policy::none())
            .retry(retry::never())
            .connect_timeout(READ)
            .read_timeout(READ)
            .timeout(TRANSFER);
        if let Some(path) = &self.ca_file {
            builder = builder.tls_certs_only(reqwest::Certificate::from_pem_bundle(
                &tokio::fs::read(path).await?,
            )?);
        }
        if let Some(key) = &self.api_key {
            let mut value = reqwest::header::HeaderValue::from_str(key)?;
            value.set_sensitive(true);
            let mut headers = reqwest::header::HeaderMap::new();
            headers.insert("X-Api-Key", value);
            builder = builder.default_headers(headers);
        }
        Ok(builder.build()?)
    }

    fn endpoint(&self, path: &str) -> String {
        format!("{}{path}", self.base_url.trim_end_matches('/'))
    }

    async fn query(&self, client: &Client) -> Result<Value> {
        let body = response_json(client.get(self.endpoint(
            "/printer/objects/query?webhooks=state&print_stats=state,filename,total_duration,print_duration,filament_used&extruder=temperature,target&heater_bed=temperature,target&fan=speed&virtual_sdcard=progress&gcode_move=speed_factor"
        )).send().await?).await?;
        let report = body.pointer("/result/status").context("missing status")?;
        // A printer can include arbitrary extra objects and raw diagnostic
        // messages. Only requested scalar telemetry leaves the lab.
        let state = report["print_stats"]["state"]
            .as_str()
            .context("missing state")?;
        ensure!(
            matches!(
                state,
                "standby" | "printing" | "paused" | "complete" | "cancelled" | "error"
            ),
            "unknown state"
        );
        let mut status = json!({"print_stats":{"state":state}});
        for (group, field) in [("webhooks", "state"), ("print_stats", "filename")] {
            if let Some(value) = report[group][field].as_str().filter(|s| s.len() <= 256) {
                status[group][field] = json!(value);
            }
        }
        for (group, field) in [
            ("print_stats", "total_duration"),
            ("print_stats", "print_duration"),
            ("print_stats", "filament_used"),
            ("extruder", "temperature"),
            ("extruder", "target"),
            ("heater_bed", "temperature"),
            ("heater_bed", "target"),
            ("fan", "speed"),
            ("virtual_sdcard", "progress"),
            ("gcode_move", "speed_factor"),
        ] {
            if report[group][field].is_number() {
                status[group][field] = report[group][field].clone();
            }
        }
        Ok(status)
    }

    pub async fn status(&self) -> Result<Value> {
        self.query(&self.client().await?).await
    }

    // Only a definitive 404 allows publishing. A matching existing digest
    // recovers a successful upload whose confirmation was lost.
    async fn verified(&self, client: &Client, filename: &str, sha256: &str) -> Result<bool> {
        let mut response = client
            .get(self.endpoint(&format!("/server/files/gcodes/{filename}")))
            .send()
            .await?;
        if response.status() == StatusCode::NOT_FOUND {
            return Ok(false);
        }
        ensure!(response.status() == StatusCode::OK, "file unavailable");
        let mut digest = Sha256::new();
        let mut total = 0;
        while let Some(bytes) = response.chunk().await? {
            total += bytes.len() as u64;
            ensure!(total <= MAX_FILE, "oversize file");
            digest.update(bytes);
        }
        ensure!(
            total > 0 && format!("{:x}", digest.finalize()) == sha256,
            "file changed"
        );
        Ok(true)
    }

    pub async fn upload(&self, file: File, filename: &str, sha256: &str) -> Result<()> {
        let client = self.client().await?;
        if self.verified(&client, filename, sha256).await? {
            return Ok(());
        }
        let len = file.metadata().await?.len();
        let part = multipart::Part::stream_with_length(file, len)
            .file_name(filename.to_owned())
            .mime_str("application/octet-stream")?;
        let form = multipart::Form::new()
            .text("root", "gcodes")
            .text("print", "false")
            .part("file", part);
        let receipt = response_json(
            client
                .post(self.endpoint("/server/files/upload"))
                .multipart(form)
                .send()
                .await?,
        )
        .await?;
        ensure!(
            receipt.pointer("/item/path").and_then(Value::as_str) == Some(filename)
                && receipt["print_started"] != true,
            "wrong upload receipt"
        );
        ensure!(
            self.verified(&client, filename, sha256).await?,
            "unconfirmed upload"
        );
        Ok(())
    }

    pub async fn prepare(&self, filename: &str, sha256: &str) -> Result<RequestBuilder> {
        let client = self.client().await?;
        ensure!(
            self.verified(&client, filename, sha256).await?,
            "file missing"
        );
        let status = self.query(&client).await?;
        ensure!(
            status.pointer("/webhooks/state").and_then(Value::as_str) == Some("ready")
                && matches!(
                    status["print_stats"]["state"].as_str(),
                    Some("standby" | "complete" | "cancelled")
                ),
            "printer not ready"
        );
        Ok(client
            .post(self.endpoint("/printer/print/start"))
            .query(&[("filename", filename)]))
    }
}

pub async fn submit(request: RequestBuilder) -> Result<()> {
    ensure!(
        response_json(request.send().await?).await?["result"] == "ok",
        "missing receipt"
    );
    Ok(())
}

async fn response_json(mut response: Response) -> Result<Value> {
    ensure!(response.status().is_success(), "printer request failed");
    let mut body = Vec::new();
    while let Some(bytes) = response.chunk().await? {
        ensure!(body.len() + bytes.len() <= 256 * 1024, "oversize response");
        body.extend_from_slice(&bytes);
    }
    Ok(serde_json::from_slice(&body)?)
}
