#![forbid(unsafe_code)]

#[cfg(test)]
mod contracts;
mod enrollment;
#[cfg(unix)]
mod gateway;
mod identity;
mod lab;
mod link;
mod providers;
mod relay;
#[cfg(windows)]
mod windows;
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
#[command(about = "Connect a remote print lab to PrintStash")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Provision a new site. Copy only its relay folder to a public relay.
    #[cfg(unix)]
    Setup {
        directory: PathBuf,
        #[arg(long, required_unless_present = "direct", conflicts_with = "direct")]
        relay: Option<String>,
        #[arg(long)]
        direct: Option<String>,
    },
    /// Replace server keypairs using a stopped site's existing CA.
    #[cfg(unix)]
    Rotate {
        gateway: PathBuf,
        destination: PathBuf,
    },
    /// Keep a gateway online and expose its private PrintStash control socket.
    #[cfg(unix)]
    Serve {
        credentials: PathBuf,
        #[arg(long)]
        socket: PathBuf,
        #[arg(long)]
        listen: Option<SocketAddr>,
    },
    /// Initialize private state on an unpaired lab without contacting a gateway.
    Prepare { directory: PathBuf },
    /// List uncertain starts or resolve a specific one after physical verification.
    Reconcile {
        directory: PathBuf,
        #[arg(long)]
        printer: Option<String>,
        #[arg(long)]
        operation: Option<String>,
        #[arg(long)]
        verified: bool,
    },
    /// Enroll a lab with a one-use invitation on stdin or in a protected file.
    Pair {
        directory: PathBuf,
        #[arg(long)]
        invitation: Option<PathBuf>,
    },
    /// Run under the Windows Service Control Manager.
    #[cfg(windows)]
    Service {
        directory: PathBuf,
        #[arg(long)]
        config: PathBuf,
    },
    /// Run the paired agent using a local printer allowlist.
    Run {
        directory: PathBuf,
        #[arg(long)]
        config: PathBuf,
    },
    /// Check local printer configuration without contacting the vault.
    Doctor {
        #[arg(long)]
        config: PathBuf,
    },
    /// Show the device fingerprint and certificate validity.
    Status { directory: PathBuf },
    /// Remove device credentials from a stopped agent. Retain the receipt journal.
    Unpair { directory: PathBuf },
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
        #[cfg(unix)]
        Command::Setup {
            directory,
            relay,
            direct,
        } => {
            let route = match (relay, direct) {
                (Some(host), None) => link::Route::Relay(host),
                (None, Some(host)) => link::Route::Direct(host),
                _ => anyhow::bail!("choose either --direct or --relay"),
            };
            return gateway::setup(&directory, route);
        }
        #[cfg(unix)]
        Command::Rotate {
            gateway,
            destination,
        } => return identity::rotate(&gateway, &destination),
        #[cfg(unix)]
        Command::Serve {
            credentials,
            socket,
            listen,
        } => return gateway::serve(&credentials, &socket, listen).await,
        Command::Prepare { directory } => {
            if !directory.try_exists()? {
                identity::private_dir(&directory)?;
            }
            let _guard = link::lock(&directory)?;
            ensure!(
                !directory.join("device.json").try_exists()?,
                "already paired"
            );
            return lab::initialize(&directory);
        }
        Command::Reconcile {
            directory,
            printer,
            operation,
            verified,
        } => return lab::reconcile(&directory, printer, operation, verified),
        Command::Pair {
            directory,
            invitation,
        } => {
            use std::io::{BufRead, IsTerminal, Read};
            let text = zeroize::Zeroizing::new(match invitation {
                Some(path) => {
                    link::private(&path)?;
                    ensure!(path.metadata()?.len() <= 16385, "invitation too long");
                    std::fs::read_to_string(path)?
                }
                None if std::io::stdin().is_terminal() => {
                    rpassword::prompt_password("Enter invitation: ")?
                }
                None => {
                    let mut line = String::new();
                    std::io::stdin().lock().take(16385).read_line(&mut line)?;
                    line
                }
            });
            return enrollment::pair(&directory, text.trim()).await;
        }
        #[cfg(windows)]
        Command::Service { directory, config } => return windows::serve(directory, config),
        Command::Run { directory, config } => return lab::run(&directory, &config).await,
        Command::Doctor { config } => return lab::check(&config),
        Command::Status { directory } => {
            let device = enrollment::Device::load(&directory)?;
            let bytes = link::decode(&device.credentials.cert)?;
            let (_, cert) = x509_parser::parse_x509_certificate(&bytes)
                .map_err(|_| anyhow::anyhow!("invalid certificate"))?;
            println!(
                "Device {} valid until {}",
                device.fingerprint(),
                cert.validity().not_after
            );
            return Ok(());
        }
        Command::Unpair { directory } => {
            let _guard = link::lock(&directory)?;
            std::fs::remove_file(directory.join("device.json"))?;
            std::fs::remove_file(directory.join("device.connect-key"))?;
            return Ok(());
        }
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
