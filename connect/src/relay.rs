use std::{net::SocketAddr, time::Duration};

use anyhow::{Result, ensure};
use futures_util::{SinkExt, StreamExt, stream::FuturesUnordered};
use tokio::{
    net::{TcpListener, TcpStream},
    time::{Instant, sleep_until, timeout},
};
use tokio_rustls::{TlsAcceptor, server::TlsStream};
use tokio_tungstenite::{WebSocketStream, accept_async_with_config, tungstenite::Message};

use crate::{Identity, Role, wire};

type Socket = WebSocketStream<TlsStream<TcpStream>>;
pub const WAIT: Duration = Duration::from_secs(20);

async fn admit(id: &Identity, acceptor: &TlsAcceptor, tcp: TcpStream) -> Result<(Role, Socket)> {
    tcp.set_nodelay(true)?;
    let tls = acceptor.accept(tcp).await?;
    let role = id.peer(tls.get_ref().1.peer_certificates())?;
    let socket = accept_async_with_config(tls, Some(wire::limits())).await?;
    Ok((role, socket))
}

// Flush a complete frame before reading another. In particular, EOF from
// the gateway must not discard the final receipt buffered for the agent.
async fn forward(mut a: Socket, mut b: Socket, service: bool) -> Result<()> {
    let mut budget: u64 = if service { 64 << 30 } else { 128 * 1024 };
    // Approval can remain silent for the full ten-minute invitation.
    // Once paired, the inner session has its own 30-second heartbeat deadline.
    let idle = Duration::from_secs(if service { 610 } else { 60 });
    loop {
        let (frame, recipient) = timeout(idle, async {
            tokio::select! {
                frame = a.next() => (frame, &mut b),
                frame = b.next() => (frame, &mut a),
            }
        })
        .await?;
        let Some(Ok(Message::Binary(data))) = frame else {
            return Ok(());
        };
        ensure!(
            !data.is_empty() && data.len() as u64 <= budget,
            "session limit"
        );
        budget -= data.len() as u64;
        timeout(
            Duration::from_secs(30),
            recipient.send(Message::Binary(data)),
        )
        .await??;
    }
}

pub async fn serve(id: Identity, listen: SocketAddr) -> Result<()> {
    let listener = TcpListener::bind(listen).await?;
    run(id, listener).await
}

pub async fn run(id: Identity, listener: TcpListener) -> Result<()> {
    let acceptor = id.server()?;
    println!("listening {}", listener.local_addr()?);
    let mut handshakes = FuturesUnordered::new();
    let mut waiting = None;
    let mut deadline = Instant::now();
    loop {
        tokio::select! {
            _ = sleep_until(deadline), if waiting.is_some() => waiting = None,
            incoming = listener.accept(), if handshakes.len() < 16 => {
                let (tcp, _) = incoming?;
                handshakes.push(timeout(Duration::from_secs(5), admit(&id, &acceptor, tcp)));
            }
            result = handshakes.next(), if !handshakes.is_empty() => {
                let Some(Ok(Ok((role, socket)))) = result else { continue };
                match waiting.take() {
                    None => {
                        deadline = Instant::now() + WAIT;
                        waiting = Some((role, socket));
                    }
                    Some((previous, first)) if previous == role => {
                        waiting = Some((previous, first));
                    }
                    Some((_, first)) => {
                        let limit = if id.service() { 7 * 3600 } else { 10 };
                        let _ = timeout(Duration::from_secs(limit), forward(first, socket, id.service())).await;
                    }
                }
            }
        }
    }
}
