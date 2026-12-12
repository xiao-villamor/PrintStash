use super::*;
use futures_util::SinkExt;
use tokio::io::duplex;
use tokio_tungstenite::{
    WebSocketStream,
    tungstenite::{Message, protocol::Role as Side},
};
use tokio_util::io::InspectReader;

fn identities() -> (Identity, Identity, Identity) {
    let dir = tempfile::tempdir().unwrap();
    let site = dir.path().join("site");
    identity::provision(&site).unwrap();
    (
        Identity::load(&site.join("gateway"), Role::Gateway).unwrap(),
        Identity::load(&site.join("agent"), Role::Agent).unwrap(),
        Identity::load(&site.join("relay"), Role::Relay).unwrap(),
    )
}

#[tokio::test]
async fn relay_cannot_read_probe() {
    let (vault, lab, _) = identities();
    let (a, b) = duplex(65536);
    let mut inbound = vec![];
    let mut outbound = vec![];
    let (left, right) = tokio::join!(
        gateway(
            &vault,
            InspectReader::new(a, |data| inbound.extend_from_slice(data))
        ),
        agent(
            &lab,
            InspectReader::new(b, |data| outbound.extend_from_slice(data))
        ),
    );
    left.unwrap();
    right.unwrap();
    for stream in [inbound, outbound] {
        assert!(!stream.is_empty());
        for plaintext in [PROBE, ACK, DONE] {
            assert!(
                !stream
                    .windows(plaintext.len())
                    .any(|bytes| bytes == plaintext)
            );
        }
    }
}

#[tokio::test]
async fn gateway_rejects_wrong_client_role() {
    let (vault, _, relay) = identities();
    for wrong in [&relay, &vault] {
        let (a, b) = duplex(65536);
        let (left, right) = tokio::join!(gateway(&vault, a), agent(wrong, b));
        assert!(left.is_err());
        assert!(right.is_err());
    }
}

#[tokio::test]
async fn agent_rejects_relay_as_gateway() {
    let (_, lab, relay) = identities();
    let (a, b) = duplex(65536);
    let (left, right) = tokio::join!(gateway(&relay, a), agent(&lab, b));
    assert!(left.is_err());
    assert!(right.unwrap_err().to_string().contains("gateway TLS"));
}

#[tokio::test]
async fn frame_boundaries() {
    for frame in [
        Message::text("text"),
        Message::binary(vec![]),
        Message::binary(vec![1; 32769]),
        Message::binary(vec![1; 32768]),
    ] {
        let (a, b) = duplex(65536);
        let mut sender = WebSocketStream::from_raw_socket(a, Side::Client, None).await;
        let receiver =
            WebSocketStream::from_raw_socket(b, Side::Server, Some(wire::limits())).await;
        let valid = frame.len() == 32768;
        sender.send(frame).await.unwrap();
        drop(sender);
        let mut data = vec![0; 32768];
        let result = wire::stream(receiver).read_exact(&mut data).await;
        if valid {
            assert_eq!(result.unwrap(), data.len());
            assert_eq!(data, vec![1; 32768]);
        } else {
            assert_eq!(result.unwrap_err().kind(), std::io::ErrorKind::InvalidData);
        }
    }
}

async fn start_relay(id: Identity) -> String {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap().to_string();
    tokio::spawn(relay::run(id, listener));
    address
}

#[tokio::test]
async fn duplicate_cannot_evict_waiting_peer() {
    let (vault, lab, relay) = identities();
    let addr = start_relay(relay).await;
    let first = dial(&vault, &addr).await.unwrap();
    let mut second = dial(&vault, &addr).await.unwrap();
    assert!(
        timeout(Duration::from_secs(3), second.read_u8())
            .await
            .unwrap()
            .is_err()
    );
    let (left, right) = tokio::join!(gateway(&vault, first), probe(&lab, Role::Agent, &addr));
    left.unwrap();
    right.unwrap();
}

#[tokio::test]
async fn waiting_peer_expires() {
    let (vault, _, relay) = identities();
    let addr = start_relay(relay).await;
    let mut first = dial(&vault, &addr).await.unwrap();
    tokio::time::pause();
    tokio::time::advance(relay::WAIT).await;
    tokio::time::resume();
    assert!(
        timeout(Duration::from_secs(3), first.read_u8())
            .await
            .unwrap()
            .is_err()
    );
}

#[tokio::test]
async fn wrong_challenge_fails() {
    let (vault, lab, _) = identities();
    let (a, b) = duplex(65536);
    let (result, ()) = tokio::join!(gateway(&vault, a), async {
        let mut tls = lab
            .client()
            .unwrap()
            .connect("gateway.connect.invalid".try_into().unwrap(), b)
            .await
            .unwrap();
        let mut request = [0; PROBE.len() + 32];
        tls.read_exact(&mut request).await.unwrap();
        request[PROBE.len()] ^= 1;
        tls.write_all(ACK).await.unwrap();
        tls.write_all(&request[PROBE.len()..]).await.unwrap();
        tls.flush().await.unwrap();
    });
    assert_eq!(result.unwrap_err().to_string(), "invalid response");
}

#[tokio::test]
async fn agent_requires_receipt() {
    let (vault, lab, _) = identities();
    let (a, b) = duplex(65536);
    let (result, ()) = tokio::join!(agent(&lab, b), async {
        let mut tls = vault.server().unwrap().accept(a).await.unwrap();
        tls.write_all(PROBE).await.unwrap();
        tls.write_all(&[1; 32]).await.unwrap();
        tls.flush().await.unwrap();
        let mut reply = [0; ACK.len() + 32];
        tls.read_exact(&mut reply).await.unwrap();
        assert!(reply.starts_with(ACK));
    });
    assert!(result.is_err());
}

#[tokio::test]
async fn transfer_budget_closes_pair() {
    let (vault, lab, relay) = identities();
    let addr = start_relay(relay).await;
    let mut a = dial(&vault, &addr).await.unwrap();
    let mut b = dial(&lab, &addr).await.unwrap();
    let mut data = vec![0; 32768];
    for i in 1..=4 {
        a.write_all(&vec![i; 32768]).await.unwrap();
        a.flush().await.unwrap();
        b.read_exact(&mut data).await.unwrap();
        assert_eq!(data, vec![i; 32768]);
    }
    b.write_u8(1).await.unwrap();
    b.flush().await.unwrap();
    assert!(
        timeout(Duration::from_secs(3), a.read_u8())
            .await
            .unwrap()
            .is_err()
    );
}
