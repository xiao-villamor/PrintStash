#![forbid(unsafe_code)]

#[cfg(test)]
mod contracts;
mod identity;
mod relay;
mod wire;

use std::{net::SocketAddr, path::PathBuf, time::Duration};

use anyhow::{Context, Result, ensure};
use clap::{Parser, Subcommand};
use identity::{Identity, Role};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    net::TcpStream,
    time::timeout,
};
use tokio_tungstenite::client_async_with_config;

#[derive(Parser)]
#[command(about = "Test an outbound-only link between a PrintStash gateway and a lab")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Create three separate credential directories valid for 24 hours.
    Init { directory: PathBuf },
    /// Listen for one pair at a time until stopped.
    Relay {
        credentials: PathBuf,
        listen: SocketAddr,
    },
    /// Test the connection from the PrintStash side, then exit.
    Gateway { credentials: PathBuf, relay: String },
    /// Test the connection from the lab side, then exit.
    Agent { credentials: PathBuf, relay: String },
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let (path, address, role) = match Cli::parse().command {
        Command::Init { directory } => return identity::provision(&directory),
        Command::Relay {
            credentials,
            listen,
        } => {
            return relay::serve(Identity::load(&credentials, Role::Relay)?, listen).await;
        }
        Command::Gateway { credentials, relay } => (credentials, relay, Role::Gateway),
        Command::Agent { credentials, relay } => (credentials, relay, Role::Agent),
    };
    let id = Identity::load(&path, role)?;
    timeout(Duration::from_secs(30), probe(&id, role, &address))
        .await
        .context("probe timed out waiting for the other endpoint")??;
    println!("authenticated round trip complete");
    Ok(())
}

async fn dial(id: &Identity, address: &str) -> Result<impl AsyncRead + AsyncWrite + Unpin + use<>> {
    let tcp = TcpStream::connect(address)
        .await
        .context("relay unavailable")?;
    tcp.set_nodelay(true)?;
    // The operator's address selects the route. The provisioned site CA and
    // fixed role name determine which relay may terminate the outer TLS hop.
    let tls = id
        .client()?
        .connect("relay.connect.invalid".try_into()?, tcp)
        .await
        .context("relay TLS")?;
    let (socket, _) = client_async_with_config(
        "wss://relay.connect.invalid/probe",
        tls,
        Some(wire::limits()),
    )
    .await
    .context("relay upgrade")?;
    Ok(wire::stream(socket))
}

async fn probe(id: &Identity, role: Role, address: &str) -> Result<()> {
    let stream = dial(id, address).await?;
    match role {
        Role::Gateway => gateway(id, stream).await,
        Role::Agent => agent(id, stream).await,
        Role::Relay => unreachable!("relay only accepts connections"),
    }
}

// Both peers dial out. Inside WSS the gateway is the TLS server. No endpoint
// accepts a target address, printer command or arbitrary payload from its peer.
const PROBE: &[u8] = b"printstash-connect/probe/1";
const DONE: &[u8] = b"printstash-connect/done/1";
const ACK: &[u8] = b"printstash-connect/ack/1";

async fn gateway(id: &Identity, stream: impl AsyncRead + AsyncWrite + Unpin) -> Result<()> {
    let mut tls = id.server()?.accept(stream).await.context("agent TLS")?;
    ensure!(
        id.peer(tls.get_ref().1.peer_certificates())? == Role::Agent,
        "expected agent"
    );
    let mut nonce = [0; 32];
    getrandom::fill(&mut nonce).context("probe randomness")?;
    tls.write_all(PROBE).await?;
    tls.write_all(&nonce).await?;
    tls.flush().await?;
    let mut response = [0; ACK.len() + 32];
    tls.read_exact(&mut response).await?;
    ensure!(
        response.starts_with(ACK) && response[ACK.len()..] == nonce,
        "invalid response"
    );
    tls.write_all(DONE).await?;
    tls.flush().await?;
    Ok(())
}

async fn agent(id: &Identity, stream: impl AsyncRead + AsyncWrite + Unpin) -> Result<()> {
    let mut tls = id
        .client()?
        .connect("gateway.connect.invalid".try_into()?, stream)
        .await
        .context("gateway TLS")?;
    let mut request = [0; PROBE.len() + 32];
    tls.read_exact(&mut request).await?;
    ensure!(request.starts_with(PROBE), "invalid probe");
    tls.write_all(ACK).await?;
    tls.write_all(&request[PROBE.len()..]).await?;
    tls.flush().await?;
    let mut confirmation = [0; DONE.len()];
    tls.read_exact(&mut confirmation).await?;
    ensure!(confirmation == DONE, "missing receipt");
    Ok(())
}
