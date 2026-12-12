use anyhow::{Context, Result, bail, ensure};
use bytes::BytesMut;
use rumqttc::{Connect, ConnectReturnCode, Packet, Publish, QoS, Subscribe, SubscribeReasonCode};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
};
use tokio_rustls::client::TlsStream;

use super::{super::Feed, Config};

const MAX_PACKET: usize = 256 * 1024;

pub(super) struct Session {
    socket: TlsStream<TcpStream>,
    incoming: BytesMut,
    serial: String,
}

pub(crate) struct Prepared {
    session: Session,
    request: Value,
}

fn sequence() -> Result<String> {
    Ok(format!(
        "{:016x}{:016x}",
        getrandom::u64()?,
        getrandom::u64()?
    ))
}

impl Session {
    async fn write(&mut self, packet: Packet) -> Result<()> {
        let mut bytes = BytesMut::new();
        packet.write(&mut bytes, MAX_PACKET)?;
        self.socket.write_all(&bytes).await?;
        self.socket.flush().await?;
        Ok(())
    }

    async fn read(&mut self) -> Result<Packet> {
        loop {
            match Packet::read(&mut self.incoming, MAX_PACKET) {
                Ok(packet) => return Ok(packet),
                Err(rumqttc::mqttbytes::Error::InsufficientBytes(_)) => {
                    ensure!(
                        self.socket.read_buf(&mut self.incoming).await? > 0,
                        "MQTT disconnected"
                    );
                }
                Err(error) => return Err(error.into()),
            }
        }
    }

    async fn publish(&mut self, body: Value) -> Result<()> {
        // QoS 0 and a one-shot socket keep starts out of any retry queue.
        self.write(Packet::Publish(Publish::new(
            format!("device/{}/request", self.serial),
            QoS::AtMostOnce,
            serde_json::to_vec(&body)?,
        )))
        .await
    }

    async fn report(&mut self) -> Result<Value> {
        let topic = format!("device/{}/report", self.serial);
        loop {
            let Packet::Publish(message) = self.read().await? else {
                bail!("unexpected MQTT packet")
            };
            if message.retain || message.dup || message.topic != topic {
                continue;
            }
            let mut body: Value = serde_json::from_slice(&message.payload)?;
            if body["print"].is_object() {
                return Ok(body["print"].take());
            }
        }
    }

    pub(super) async fn fresh(config: &Config) -> Result<(Self, Value)> {
        let tcp = TcpStream::connect((config.host, config.mqtt_port)).await?;
        let socket = config
            .tls(false)
            .await?
            .connect(config.serial.clone().try_into()?, tcp)
            .await?;
        let mut session = Self {
            socket,
            incoming: BytesMut::new(),
            serial: config.serial.clone(),
        };
        let mut login = Connect::new(format!("ps{:016x}", getrandom::u64()?));
        login.set_login("bblp", config.access_code.clone());
        session.write(Packet::Connect(login)).await?;
        ensure!(
            matches!(session.read().await?, Packet::ConnAck(ack) if ack.code == ConnectReturnCode::Success && !ack.session_present),
            "MQTT login refused"
        );
        let mut sub = Subscribe::new(format!("device/{}/report", config.serial), QoS::AtMostOnce);
        sub.pkid = 1;
        session.write(Packet::Subscribe(sub)).await?;
        ensure!(
            matches!(session.read().await?, Packet::SubAck(ack) if ack.pkid==1 && ack.return_codes == [SubscribeReasonCode::Success(QoS::AtMostOnce)]),
            "MQTT subscription refused"
        );
        session.publish(json!({"pushing":{"sequence_id":sequence()?,"command":"pushall","version":1,"push_target":1}})).await?;
        loop {
            let report = session.report().await?;
            // Deltas may arrive immediately after subscribing. Never treat one
            // as proof the printer is idle or use an earlier session's state.
            if report["command"] == "push_status" && report["msg"] == 0 {
                return Ok((session, report));
            }
        }
    }

    pub(super) fn prepare(
        self,
        report: &Value,
        name: &str,
        plate: Option<u32>,
        task: Option<&str>,
        feeds: Option<&[Feed]>,
    ) -> Result<Prepared> {
        ensure!(
            matches!(report["gcode_state"].as_str(), Some("IDLE" | "FINISH")),
            "printer busy"
        );
        let mut request = if name.ends_with(".3mf") {
            let plate = plate.context("missing plate")?;
            let task = task.context("missing project identity")?;
            ensure!(task.parse::<i32>()? > 0, "invalid project identity");
            let mut command = json!({
                "command":"project_file","task_id":task,"subtask_id":task,"project_id":task,
                "url":format!("file:///sdcard/cache/{name}"),
                "param":format!("Metadata/plate_{plate}.gcode"),"ams_mapping2":[]
            });
            if let Some(feeds) = feeds {
                super::feeds::apply(&self.serial, report, feeds, &mut command)?;
            }
            command
        } else {
            ensure!(
                plate.is_none() && task.is_none() && feeds.is_none(),
                "unexpected project metadata"
            );
            json!({"command":"gcode_file","param":format!("/cache/{name}")})
        };
        request["sequence_id"] = Value::String(sequence()?);
        Ok(Prepared {
            session: self,
            request,
        })
    }
}

impl Prepared {
    pub(crate) async fn submit(mut self) -> Result<()> {
        self.session.publish(json!({"print":self.request})).await?;
        loop {
            let reply = self.session.report().await?;
            if self.request["command"] == reply["command"]
                && self.request["sequence_id"] == reply["sequence_id"]
            {
                ensure!(reply["result"] == "SUCCESS", "unconfirmed print");
                return Ok(());
            }
        }
    }
}

fn number(value: &Value) -> Option<f64> {
    value
        .as_f64()
        .or_else(|| value.as_str()?.parse().ok())
        .filter(|n| n.is_finite())
}

pub(super) fn snapshot(report: &Value, serial: &str) -> Result<Value> {
    let state = match report["gcode_state"].as_str() {
        Some("IDLE") => "standby",
        Some("PREPARE" | "SLICING" | "RUNNING") => "printing",
        Some("PAUSE") => "paused",
        Some("FINISH") => "complete",
        Some("FAILED") => "error",
        _ => bail!("unknown print state"),
    };
    let mut status = json!({"print_stats":{"state":state},"bambu_device":{"serial_prefix":serial.get(..3)},
        "material_slots":super::feeds::slots(report)});
    let stats = &mut status["print_stats"];
    if let Some(name) = report["gcode_file"]
        .as_str()
        .filter(|n| !n.is_empty())
        .or_else(|| report["subtask_name"].as_str())
    {
        stats["filename"] = json!(name.rsplit(['/', '\\']).next());
    }
    for (native, field) in [
        ("subtask_id", "external_subtask_id"),
        ("task_id", "external_task_id"),
        ("project_id", "external_project_id"),
        ("gcode_file", "external_gcode_file"),
        ("plate_num", "external_plate_index"),
        ("layer_num", "external_current_layer"),
        ("total_layer_num", "external_total_layers"),
        ("mc_remaining_time", "remaining_minutes"),
        ("nozzle_diameter", "external_nozzle_diameter"),
    ] {
        if report[native].is_number()
            || report[native]
                .as_str()
                .is_some_and(|s| !s.is_empty() && s.len() <= 256)
        {
            stats[field] = report[native].clone();
        }
    }
    if let Some(p) = number(&report["mc_percent"]) {
        status["virtual_sdcard"] = json!({"progress":(p/100.).clamp(0.,1.)});
    }
    for (source, group, field) in [
        ("nozzle_temper", "extruder", "temperature"),
        ("nozzle_target_temper", "extruder", "target"),
        ("bed_temper", "heater_bed", "temperature"),
        ("bed_target_temper", "heater_bed", "target"),
        (
            "chamber_temper",
            "temperature_sensor chamber",
            "temperature",
        ),
    ] {
        if let Some(temp) = number(&report[source]) {
            status[group][field] = json!(temp);
        }
    }
    if let Some(speed) = number(&report["cooling_fan_speed"]).filter(|n| (0.0..=15.0).contains(n)) {
        status["fan"] = json!({"speed":speed/15.0});
    }
    Ok(status)
}
