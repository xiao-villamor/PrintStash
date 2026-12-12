use bytes::BytesMut;
use rumqttc::{ConnAck, ConnectReturnCode, Packet, Publish, QoS, SubAck, SubscribeReasonCode};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::sync::Arc;
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::{TcpListener, TcpStream},
};
use tokio_rustls::{
    TlsAcceptor,
    rustls::{
        HandshakeKind, ServerConfig, crypto::aws_lc_rs::default_provider,
        pki_types::PrivatePkcs8KeyDer, version::TLS12,
    },
    server::TlsStream,
};

use super::{
    super::{Driver, Feed, StartRefused},
    Config,
};

const GCODE: &[u8] = b"; printer fixture\n";
const SERIAL: &str = "01S000000000001";
type Socket = TlsStream<TcpStream>;

struct Lab {
    tls: TlsAcceptor,
    mqtt: TcpListener,
    ftp: TcpListener,
}

impl Lab {
    async fn setup() -> (Self, Config) {
        let cert = rcgen::generate_simple_self_signed(vec![SERIAL.to_string()]).unwrap();
        let fingerprint = format!("{:x}", Sha256::digest(cert.cert.der()));
        let server = ServerConfig::builder_with_provider(default_provider().into())
            .with_protocol_versions(&[&TLS12])
            .unwrap()
            .with_no_client_auth()
            .with_single_cert(
                vec![cert.cert.der().clone()],
                PrivatePkcs8KeyDer::from(cert.signing_key.serialize_der()).into(),
            )
            .unwrap();
        let mqtt = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let ftp = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let config = Config {
            host: ftp.local_addr().unwrap().ip(),
            serial: SERIAL.to_owned(),
            access_code: format!("{:016x}", getrandom::u64().unwrap()),
            mqtt_port: mqtt.local_addr().unwrap().port(),
            ftps_port: ftp.local_addr().unwrap().port(),
            ca_file: None,
            mqtt_sha256: Some(fingerprint.clone()),
            ftps_sha256: Some(fingerprint),
        };
        (
            Self {
                tls: TlsAcceptor::from(Arc::new(server)),
                mqtt,
                ftp,
            },
            config,
        )
    }

    async fn serve_ftps(&self, upload: bool) {
        let mut control = BufReader::new(
            self.tls
                .accept(self.ftp.accept().await.unwrap().0)
                .await
                .unwrap(),
        );
        respond(&mut control, "220 Welcome").await;
        for (command, reply) in [
            ("USER bblp", "331 password"),
            ("PASS ", "230 accepted"),
            ("PBSZ 0", "200 ok"),
            ("PROT P", "200 private"),
            ("TYPE I", "200 binary"),
        ] {
            expect(&mut control, command).await;
            respond(&mut control, reply).await;
        }
        if upload {
            expect(&mut control, "SIZE /cache/test.gcode").await;
            respond(&mut control, "550 missing").await;
        }
        for store in [true, false] {
            if store && !upload {
                continue;
            }
            expect(&mut control, "PASV").await;
            let passive = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let [hi, lo] = passive.local_addr().unwrap().port().to_be_bytes();
            // The caller must ignore this non-routable advertised IP.
            respond(
                &mut control,
                &format!("227 Entering Passive Mode (192,0,2,42,{hi},{lo})"),
            )
            .await;
            let tcp = passive.accept().await.unwrap().0;
            expect(
                &mut control,
                if store {
                    "STOR /cache/."
                } else if upload {
                    "RETR /cache/."
                } else {
                    "RETR /cache/test.gcode"
                },
            )
            .await;
            respond(&mut control, "150 transfer").await;
            let mut data = self.tls.accept(tcp).await.unwrap();
            assert_eq!(
                data.get_ref().1.handshake_kind(),
                Some(HandshakeKind::Resumed)
            );
            if store {
                let mut bytes = Vec::new();
                data.read_to_end(&mut bytes).await.unwrap();
                assert_eq!(bytes, GCODE);
            } else {
                data.write_all(GCODE).await.unwrap();
                data.shutdown().await.unwrap();
            }
            respond(&mut control, "226 complete").await;
        }
        if upload {
            expect(&mut control, "SIZE /cache/test.gcode").await;
            respond(&mut control, "550 missing").await;
            expect(&mut control, "RNFR /cache/.").await;
            respond(&mut control, "350 rename").await;
            expect(&mut control, "RNTO /cache/test.gcode").await;
            respond(&mut control, "250 complete").await;
        }
    }

    async fn mqtt_status(&self, state: &str) -> Socket {
        let mut client = self
            .tls
            .accept(self.mqtt.accept().await.unwrap().0)
            .await
            .unwrap();
        assert!(
            matches!(packet(&mut client).await,Packet::Connect(login) if login.clean_session && login.login.is_some())
        );
        send(
            &mut client,
            Packet::ConnAck(ConnAck::new(ConnectReturnCode::Success, false)),
        )
        .await;
        let Packet::Subscribe(sub) = packet(&mut client).await else {
            panic!("missing subscribe")
        };
        let topic = format!("device/{SERIAL}/report");
        assert_eq!(sub.filters[0].path, topic);
        send(
            &mut client,
            Packet::SubAck(SubAck::new(
                sub.pkid,
                vec![SubscribeReasonCode::Success(QoS::AtMostOnce)],
            )),
        )
        .await;
        let query = request(&mut client).await;
        assert_eq!(query["pushing"]["command"], "pushall");
        for (retained, kind, reported) in [(true, 0, "IDLE"), (false, 1, "IDLE"), (false, 0, state)]
        {
            let report = json!({"print":{"command":"push_status","gcode_state":reported,"msg":kind,"nozzle_temper":209,"mc_percent":72}});
            let mut publish = Publish::new(&topic, QoS::AtMostOnce, report.to_string());
            publish.retain = retained;
            send(&mut client, Packet::Publish(publish)).await;
        }
        client
    }
}

async fn expect(socket: &mut BufReader<Socket>, prefix: &str) {
    let mut line = String::new();
    socket.read_line(&mut line).await.unwrap();
    assert!(line.starts_with(prefix), "unexpected FTPS command");
}
async fn respond(socket: &mut BufReader<Socket>, message: &str) {
    socket
        .get_mut()
        .write_all(format!("{message}\r\n").as_bytes())
        .await
        .unwrap();
    socket.get_mut().flush().await.unwrap();
}

async fn packet(socket: &mut Socket) -> Packet {
    let mut buf = BytesMut::new();
    loop {
        match Packet::read(&mut buf, 65536) {
            Ok(p) => return p,
            Err(rumqttc::mqttbytes::Error::InsufficientBytes(_)) => {
                assert_ne!(socket.read_buf(&mut buf).await.unwrap(), 0)
            }
            Err(_) => panic!("invalid MQTT packet"),
        }
    }
}

async fn request(socket: &mut Socket) -> Value {
    let Packet::Publish(p) = packet(socket).await else {
        panic!("missing request")
    };
    assert_eq!(p.topic, format!("device/{SERIAL}/request"));
    assert_eq!(p.qos, QoS::AtMostOnce);
    assert!(!p.retain);
    serde_json::from_slice(&p.payload).unwrap()
}

async fn send(socket: &mut Socket, p: Packet) {
    let mut buf = BytesMut::new();
    p.write(&mut buf, 65536).unwrap();
    socket.write_all(&buf).await.unwrap();
    socket.flush().await.unwrap();
}

#[tokio::test]
async fn verifies_upload_before_explicit_start() {
    let (lab, config) = Lab::setup().await;
    let device = Driver::BambuLan(config);
    let agent = async {
        let file = tempfile::NamedTempFile::new().unwrap();
        std::fs::write(file.path(), GCODE).unwrap();
        let digest = format!("{:x}", Sha256::digest(GCODE));
        device
            .upload(file.path(), "test.gcode", &digest)
            .await
            .unwrap();
        device
            .start("test.gcode", &digest, None, None, None, i64::MAX)
            .await
            .unwrap();
    };
    let server = async {
        lab.serve_ftps(true).await;
        lab.serve_ftps(false).await;
        let mut client = lab.mqtt_status("IDLE").await;
        let cmd = request(&mut client).await;
        assert_eq!(cmd["print"]["command"], "gcode_file");
        assert_eq!(cmd["print"]["param"], "/cache/test.gcode");
        for (seq, result) in [
            (json!("old"), "FAIL"),
            (cmd["print"]["sequence_id"].clone(), "SUCCESS"),
        ] {
            let ack = json!({"print":{"command":"gcode_file","sequence_id":seq,"result":result}});
            send(
                &mut client,
                Packet::Publish(Publish::new(
                    format!("device/{SERIAL}/report"),
                    QoS::AtMostOnce,
                    ack.to_string(),
                )),
            )
            .await;
        }
    };
    tokio::join!(agent, server);
}

#[tokio::test]
async fn requires_fresh_full_idle_snapshot() {
    let (lab, config) = Lab::setup().await;
    let device = Driver::BambuLan(config);
    let agent = async {
        let snapshot = device.status().await.unwrap();
        assert_eq!(snapshot["print_stats"]["state"], "printing");
        assert_eq!(snapshot["extruder"]["temperature"], 209.);
        assert_eq!(snapshot["virtual_sdcard"]["progress"], 0.72);
        let digest = format!("{:x}", Sha256::digest(GCODE));
        for state in ["PREPARE", "FAILED"] {
            let result = device
                .start("test.gcode", &digest, None, None, None, i64::MAX)
                .await;
            assert!(result.unwrap_err().is::<StartRefused>(), "accepted {state}");
        }
    };
    let server = async {
        lab.mqtt_status("RUNNING").await;
        for state in ["PREPARE", "FAILED"] {
            lab.serve_ftps(false).await;
            let mut client = lab.mqtt_status(state).await;
            assert!(
                client.read_u8().await.is_err(),
                "unexpected start in {state}"
            );
        }
    };
    tokio::join!(agent, server);
}

#[tokio::test]
async fn wrong_pin_rejects_before_login() {
    let (lab, mut config) = Lab::setup().await;
    config.mqtt_sha256 = Some("00".repeat(32));
    let device = Driver::BambuLan(config);
    let server = async {
        assert!(
            lab.tls
                .accept(lab.mqtt.accept().await.unwrap().0)
                .await
                .is_err()
        );
    };
    let (result, ()) = tokio::join!(device.status(), server);
    assert!(result.is_err());
}

#[test]
fn maps_only_verified_trays() {
    let report = json!({"ams":{"ams":[{"id":"0","tray":[{"id":"1","tray_type":"PLA","tray_color":"223344FF"}]},{"id":"1","tray":[]}],"tray_exist_bits":"02"}});
    let mut feeds = [Feed {
        slot: 1,
        material: "PLA".into(),
        color: "#223344".into(),
    }];
    let mut cmd = json!({});
    super::feeds::apply(SERIAL, &report, &feeds, &mut cmd).unwrap();
    assert_eq!(cmd["ams_mapping"], json!([1, -1, -1, -1, -1, -1, -1, -1]));
    assert_eq!(cmd["ams_mapping2"], json!([{"ams_id":0,"slot_id":1}]));
    assert_eq!(cmd["use_ams"], true);
    feeds[0].color = "#823455".into();
    assert!(super::feeds::apply(SERIAL, &report, &feeds, &mut cmd).is_err());
    feeds[0].slot = 17;
    assert!(super::feeds::apply(SERIAL, &report, &feeds, &mut cmd).is_err());
}

#[tokio::test]
async fn project_identity() {
    let (lab, config) = Lab::setup().await;
    let device = Driver::BambuLan(config);
    let agent = async {
        let digest = format!("{:x}", Sha256::digest(GCODE));
        device
            .start(
                "test.gcode.3mf",
                &digest,
                Some(2),
                Some("123"),
                None,
                i64::MAX,
            )
            .await
            .unwrap();
    };
    let server = async {
        lab.serve_ftps(false).await;
        let mut client = lab.mqtt_status("IDLE").await;
        let body = request(&mut client).await;
        let cmd = &body["print"];
        assert_eq!(cmd["command"], "project_file");
        assert_eq!(cmd["url"], "file:///sdcard/cache/test.gcode.3mf");
        assert_eq!(cmd["param"], "Metadata/plate_2.gcode");
        for key in ["project_id", "task_id", "subtask_id"] {
            assert_eq!(cmd[key], "123");
        }
        let ack = json!({"print":{"command":"project_file","sequence_id":cmd["sequence_id"],"result":"SUCCESS"}});
        send(
            &mut client,
            Packet::Publish(Publish::new(
                format!("device/{SERIAL}/report"),
                QoS::AtMostOnce,
                ack.to_string(),
            )),
        )
        .await;
    };
    tokio::join!(agent, server);
}
