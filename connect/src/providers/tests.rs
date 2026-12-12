use super::*;
use serde_json::json;
use sha2::{Digest, Sha256};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::TcpListener,
};

const CODE: &str = "; sample\nG4 P5\n";
const READY: &str =
    r#"{"result":{"status":{"print_stats":{"state":"standby"},"webhooks":{"state":"ready"}}}}"#;
const DOWNLOAD: &str = "GET /server/files/gcodes/test.gcode";
const QUERY: &str = "GET /printer/objects/query?";
const START: &str = "POST /printer/print/start?filename=test.gcode";

fn digest() -> String {
    format!("{:x}", Sha256::digest(CODE))
}

fn moon(url: &str) -> Driver {
    serde_json::from_value(json!({"provider":"moonraker","base_url":url})).unwrap()
}

#[test]
fn rejects_unsafe_configuration() {
    for url in [
        "ftp://host",
        "http://user@host",
        "http://host?key",
        "http://host/path",
        "http://host#fragment",
    ] {
        assert!(moon(url).validate().is_err());
    }
    let mut bambu = json!({"provider":"bambu_lan","host":"127.0.0.1","serial":"LABPRINT001","access_code":format!("{:016x}",getrandom::u64().unwrap())});
    for field in [None, Some("mqtt_sha256")] {
        if let Some(key) = field {
            bambu[key] = json!(digest());
        }
        assert!(
            serde_json::from_value::<Driver>(bambu.clone())
                .unwrap()
                .validate()
                .is_err()
        );
    }
    bambu["ftps_sha256"] = json!(digest());
    serde_json::from_value::<Driver>(bambu.clone())
        .unwrap()
        .validate()
        .unwrap();
    bambu["serial"] = json!("DEVICE/#");
    assert!(
        serde_json::from_value::<Driver>(bambu)
            .unwrap()
            .validate()
            .is_err()
    );
    assert!(
        serde_json::from_value::<Driver>(
            json!({"provider":"moonraker","base_url":"http://host","proxy":"bad"})
        )
        .is_err()
    );
}

#[test]
fn rejects_invalid_artifact_identity() {
    let client = moon("http://127.0.0.1");
    for name in [
        "../test.gcode",
        "cmd\r\n.gcode",
        "test.3mf",
        "file?run.gcode",
        ".hidden.gcode",
        "a\\b.gcode",
        "file.bin",
    ] {
        assert!(client.validate_file(name, &digest()).is_err());
    }
    assert!(client.validate_file("test.gcode", "invalid").is_err());
}

// Speak HTTP on a real listener so redirects, multipart framing, dropped
// connections and accidental extra submissions go through the normal client.
async fn moon_server(
    replies: Vec<(&'static str, u16, &'static str)>,
) -> (Driver, tokio::task::JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let client = moon(&format!("http://{}", listener.local_addr().unwrap()));
    let task = tokio::spawn(async move {
        for (prefix, code, body) in replies {
            let mut socket = BufReader::new(listener.accept().await.unwrap().0);
            let mut line = String::new();
            socket.read_line(&mut line).await.unwrap();
            assert!(line.starts_with(prefix), "{line:?} expected {prefix}");
            let mut length = 0;
            loop {
                line.clear();
                assert_ne!(socket.read_line(&mut line).await.unwrap(), 0);
                if line == "\r\n" {
                    break;
                }
                if let Some(value) = line.to_ascii_lowercase().strip_prefix("content-length: ") {
                    length = value.trim().parse().unwrap();
                }
            }
            if prefix.ends_with("/upload") {
                let mut payload = vec![0; length];
                socket.read_exact(&mut payload).await.unwrap();
                let text = std::str::from_utf8(&payload).unwrap();
                assert!(text.contains("name=\"print\"\r\n\r\nfalse"));
                assert!(text.contains("filename=\"test.gcode\"") && text.contains(CODE));
            }
            if code != 0 {
                socket.write_all(format!("HTTP/1.1 {code} response\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",body.len()).as_bytes()).await.unwrap();
            }
        }
    });
    (client, task)
}

async fn start(d: &Driver) -> Result<()> {
    d.start("test.gcode", &digest(), None, None, None, i64::MAX)
        .await
}

#[tokio::test]
async fn moonraker_publish_then_start() {
    let (d, task) = moon_server(vec![
        (QUERY, 200, READY),
        (DOWNLOAD, 404, ""),
        (
            "POST /server/files/upload",
            201,
            r#"{"item":{"path":"test.gcode"},"print_started":false}"#,
        ),
        (DOWNLOAD, 200, CODE),
        (DOWNLOAD, 200, CODE),
        (QUERY, 200, READY),
        (START, 200, r#"{"result":"ok"}"#),
    ])
    .await;
    assert_eq!(d.status().await.unwrap()["print_stats"]["state"], "standby");
    let file = tempfile::NamedTempFile::new().unwrap();
    std::fs::write(file.path(), CODE).unwrap();
    d.upload(file.path(), "test.gcode", &digest())
        .await
        .unwrap();
    start(&d).await.unwrap();
    task.await.unwrap();
}

#[tokio::test]
async fn refuses_changed_file() {
    let (d, task) = moon_server(vec![(DOWNLOAD, 200, "changed")]).await;
    assert!(start(&d).await.unwrap_err().is::<StartRefused>());
    task.await.unwrap();
}

#[tokio::test]
async fn refuses_unready_printer() {
    for status in [
        r#"{"result":{"status":{"print_stats":{"state":"error"},"webhooks":{"state":"ready"}}}}"#,
        r#"{"result":{"status":{"print_stats":{"state":"printing"},"webhooks":{"state":"ready"}}}}"#,
        r#"{"result":{"status":{"print_stats":{"state":"standby"}}}}"#,
        r#"{"result":{"status":{"print_stats":{"state":"paused"},"webhooks":{"state":"ready"}}}}"#,
        r#"{"result":{"status":{"print_stats":{"state":"standby"},"webhooks":{"state":"shutdown"}}}}"#,
    ] {
        let (d, task) = moon_server(vec![(DOWNLOAD, 200, CODE), (QUERY, 200, status)]).await;
        assert!(start(&d).await.unwrap_err().is::<StartRefused>());
        task.await.unwrap();
    }
}

#[tokio::test]
async fn dropped_reply_is_unknown() {
    let (d, task) = moon_server(vec![
        (DOWNLOAD, 200, CODE),
        (QUERY, 200, READY),
        (START, 0, ""),
    ])
    .await;
    assert!(!start(&d).await.unwrap_err().is::<StartRefused>());
    task.await.unwrap();
}

#[tokio::test]
async fn resolves_existing_file_by_digest() {
    for (bytes, matches) in [(CODE, true), ("changed", false)] {
        let (d, task) = moon_server(vec![(DOWNLOAD, 200, bytes)]).await;
        let file = tempfile::NamedTempFile::new().unwrap();
        std::fs::write(file.path(), CODE).unwrap();
        assert_eq!(
            d.upload(file.path(), "test.gcode", &digest()).await.is_ok(),
            matches
        );
        task.await.unwrap();
    }
}

#[tokio::test]
async fn expired_intent_never_connects() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let d = moon(&format!("http://{}", listener.local_addr().unwrap()));
    assert!(
        d.start("test.gcode", &digest(), None, None, None, 0)
            .await
            .unwrap_err()
            .is::<StartRefused>()
    );
    assert!(
        timeout(Duration::from_millis(10), listener.accept())
            .await
            .is_err()
    );
}

#[tokio::test]
async fn unconfirmed_publish_is_rejected() {
    let (d, task) = moon_server(vec![
        (DOWNLOAD, 404, ""),
        (
            "POST /server/files/upload",
            201,
            r#"{"item":{"path":"test.gcode"},"print_started":false}"#,
        ),
        (DOWNLOAD, 200, "changed"),
    ])
    .await;
    let file = tempfile::NamedTempFile::new().unwrap();
    std::fs::write(file.path(), CODE).unwrap();
    assert!(
        d.upload(file.path(), "test.gcode", &digest())
            .await
            .is_err()
    );
    task.await.unwrap();
}

#[tokio::test]
async fn allows_only_telemetry() {
    let (d, task) = moon_server(vec![(QUERY,200,r#"{"result":{"status":{"print_stats":{"state":"printing","auth":"hidden","message":"private"},"webhooks":{"state":"ready","local":"only"},"extruder":{"temperature":211,"target":{"nested":"data"}},"configfile":{"settings":"private"}}}}"#)]).await;
    assert_eq!(
        d.status().await.unwrap(),
        json!({"print_stats":{"state":"printing"},"webhooks":{"state":"ready"},"extruder":{"temperature":211}})
    );
    task.await.unwrap();
}

#[test]
fn rejects_plaintext_api_key() {
    for (url, allowed) in [
        ("http://printer", false),
        ("http://10.2.0.3", false),
        ("http://127.0.0.1:7125", true),
        ("https://printer", true),
    ] {
        let config: Driver=serde_json::from_value(json!({"provider":"moonraker","base_url":url,"api_key":format!("{:016x}",getrandom::u64().unwrap())})).unwrap();
        assert_eq!(config.validate().is_ok(), allowed);
    }
}
