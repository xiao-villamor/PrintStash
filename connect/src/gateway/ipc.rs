use std::{
    fs,
    os::unix::fs::{FileTypeExt, PermissionsExt},
    path::Path,
    sync::Arc,
    time::Duration,
};

use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::{UnixListener, UnixStream},
    sync::{Semaphore, mpsc, oneshot},
    time::timeout,
};

use super::{Call, Shared};
use crate::link::*;

pub(super) async fn serve(socket: &Path, site: Shared) -> Result<()> {
    let dir = socket.parent().context("missing socket directory")?;
    ensure!(
        dir.is_absolute()
            && dir.canonicalize()? == dir
            && fs::metadata(dir)?.permissions().mode() & 0o077 == 0,
        "socket directory must be private and absolute"
    );
    if let Ok(meta) = socket.symlink_metadata() {
        ensure!(
            meta.file_type().is_socket(),
            "refusing to replace non-socket"
        );
        match UnixStream::connect(socket).await {
            Err(e) if e.kind() == std::io::ErrorKind::ConnectionRefused => fs::remove_file(socket)?,
            _ => anyhow::bail!("socket already in use"),
        }
    }
    let listener = UnixListener::bind(socket)?;
    fs::set_permissions(socket, fs::Permissions::from_mode(0o600))?;
    let limit = Arc::new(Semaphore::new(48));
    println!("gateway ready");
    loop {
        let permit = limit.clone().acquire_owned().await?;
        let (stream, _) = listener.accept().await?;
        let site = site.clone();
        tokio::spawn(async move {
            let _permit = permit;
            let mut socket = BufReader::new(stream);
            if let Ok(reply) = handle(&site, &mut socket).await {
                let _ = respond(&mut socket, &reply).await;
            }
        });
    }
}

type Local = BufReader<UnixStream>;
async fn respond(socket: &mut Local, message: &Value) -> Result<()> {
    let mut bytes = serde_json::to_vec(message)?;
    bytes.push(b'\n');
    timeout(TIMEOUT, socket.write_all(&bytes)).await??;
    Ok(())
}
async fn read(socket: &mut Local) -> Result<Value> {
    let mut bytes = vec![];
    timeout(
        TIMEOUT,
        socket.take(FRAME as u64).read_until(b'\n', &mut bytes),
    )
    .await??;
    ensure!(bytes.last() == Some(&b'\n'), "missing frame delimiter");
    Ok(serde_json::from_slice(&bytes)?)
}

async fn handle(site: &Shared, socket: &mut Local) -> Result<Value> {
    let mut body = read(socket).await?;
    let Some(op) = body["op"].as_str().map(str::to_owned) else {
        return Ok(error("connect_invalid"));
    };
    let sender = {
        let mut state = site.lock().await;
        match op.as_str() {
            "site" => return Ok(success(state.status())),
            "invite" => {
                let Ok(invite) = state.ca.invite() else {
                    return Ok(error("connect_conflict"));
                };
                state.change.send_replace(());
                return Ok(success(invite));
            }
            "approve" | "revoke" => {
                let Some(key) = body["fingerprint"].as_str() else {
                    return Ok(error("connect_invalid"));
                };
                if state.ca.decide(key, op == "approve").is_err() {
                    return Ok(error("connect_stale"));
                }
                state.session = None;
                state.printers.clear();
                state.change.send_replace(());
                return Ok(success(json!({})));
            }
            "status" | "upload" | "start" | "lookup" | "resolve" => {}
            _ => return Ok(error("connect_invalid")),
        }
        let Some(key) = body["fingerprint"].as_str() else {
            return Ok(error("connect_invalid"));
        };
        if !state.ca.grant.active(key) {
            return Ok(error("connect_denied"));
        }
        let Some(sender) = state.session.clone() else {
            return Ok(error("connect_offline"));
        };
        let Some(printer) = state
            .printers
            .iter()
            .find(|p| body["printer"] == p.id && body["generation"] == p.generation)
        else {
            return Ok(error("connect_stale"));
        };
        if (op == "upload" && !printer.upload) || (op == "start" && !printer.start) {
            return Ok(error("connect_denied"));
        }
        sender
    };
    if op == "start" {
        body["expires"] = json!(now() + 15);
    }
    let reply = call(&sender, body.clone()).await;
    if op != "upload" || reply["ok"] != true {
        return Ok(reply);
    }
    let mut offset = reply["data"]["offset"].as_u64().context("invalid offset")?;
    let size = body["size"].as_u64().context("invalid size")?;
    ensure!(offset <= size && size <= 4 << 30, "bad transfer bounds");
    respond(socket, &reply).await?;
    let mut block = vec![0; BLOCK];
    while offset < size {
        let count = (size - offset).min(BLOCK as u64) as usize;
        timeout(TIMEOUT, socket.read_exact(&mut block[..count])).await??;
        let mut chunk = body.clone();
        chunk["op"] = json!("block");
        chunk["offset"] = json!(offset);
        chunk["bytes"] = json!(encode(&block[..count]));
        let result = call(&sender, chunk).await;
        if result["ok"] != true {
            return Ok(result);
        }
        offset += count as u64;
    }
    body["op"] = json!("stage");
    let staged = call(&sender, body.clone()).await;
    if staged["ok"] != true {
        return Ok(staged);
    }
    // The backend rechecks access and takes the printer lease after the
    // potentially long WAN transfer. A lost caller never authorizes publish.
    respond(socket, &success(json!({"staged":true}))).await?;
    ensure!(
        read(socket).await? == json!({"op":"publish"}),
        "publish confirmation required"
    );
    body["op"] = json!("publish");
    Ok(call(&sender, body).await)
}

async fn call(sender: &mpsc::Sender<Call>, request: Value) -> Value {
    let start = request["op"] == "start";
    let secs = match request["op"].as_str() {
        Some("start" | "publish" | "stage") => 140,
        _ => 20,
    };
    let (reply, rx) = oneshot::channel();
    if sender.try_send(Call { request, reply }).is_err() {
        return error("connect_busy");
    }
    match timeout(Duration::from_secs(secs), rx).await {
        Ok(Ok(response)) => response,
        _ if start => error("dispatch_outcome_unknown"),
        _ => error("connect_offline"),
    }
}
