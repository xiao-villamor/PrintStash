mod receipts;
mod spool;

use std::{collections::HashMap, fs, path::Path, time::Duration};

use anyhow::{Context, Result, ensure};
use futures_util::{StreamExt, stream::FuturesUnordered};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::{
    sync::Mutex,
    time::{Instant, timeout},
};

use crate::{
    enrollment::{self, Device},
    link::*,
    providers::{Driver, Feed, StartRefused},
};
use receipts::{Claim, Ledger};
use spool::Spool;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    printers: Vec<Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Local {
    id: String,
    name: String,
    #[serde(default)]
    upload: bool,
    #[serde(default)]
    start: bool,
    driver: Driver,
}
struct Machine {
    public: Printer,
    driver: Driver,
    control: Mutex<()>,
}
struct Farm {
    key: String,
    printers: HashMap<String, Machine>,
    spool: Mutex<Spool>,
    ledger: Mutex<Ledger>,
}

#[derive(Deserialize, Serialize, PartialEq)]
struct Manifest {
    printer: String,
    generation: String,
    name: String,
    sha256: String,
    size: u64,
}

#[derive(Deserialize, Serialize)]
struct Start {
    printer: String,
    generation: String,
    name: String,
    sha256: String,
    operation: String,
    plate: Option<u32>,
    subtask: Option<String>,
    feeds: Option<Vec<Feed>>,
    #[serde(skip_serializing)]
    expires: i64,
}

impl Start {
    fn request_key(&self) -> Result<String> {
        Ok(sha(&serde_json::to_vec(self)?))
    }
}

fn printers(config: &Path, secret: &[u8]) -> Result<HashMap<String, Machine>> {
    use hmac::{Hmac, Mac};
    private(config)?;
    ensure!(
        config.metadata()?.len() <= FRAME as u64,
        "configuration too large"
    );
    let raw = zeroize::Zeroizing::new(fs::read(config)?);
    ensure!(raw.len() <= FRAME, "configuration too large");
    let config: Config = serde_json::from_slice(&raw)
        .map_err(|_| anyhow::anyhow!("invalid printer configuration"))?;
    ensure!(config.printers.len() <= 256, "too many printers");
    let mut printers = HashMap::new();
    let mut targets = std::collections::HashSet::new();
    for value in config.printers {
        // Device-bound generations avoid exposing a dictionary check for a
        // short printer access code. Any local policy change invalidates a binding.
        let mut mac = Hmac::<sha2::Sha256>::new_from_slice(secret)?;
        mac.update(&serde_json::to_vec(&value)?);
        let generation = format!("{:x}", mac.finalize().into_bytes());
        let target = &value["driver"];
        let endpoint = match target["provider"].as_str() {
            Some("moonraker") => target["base_url"].as_str(),
            Some("bambu_lan") => target["serial"].as_str(),
            _ => None,
        }
        .context("missing driver identity")?;
        ensure!(
            targets.insert(endpoint.trim_end_matches('/').to_ascii_lowercase()),
            "duplicate printer endpoint"
        );
        let p: Local =
            serde_json::from_value(value).map_err(|_| anyhow::anyhow!("invalid printer entry"))?;
        p.driver
            .validate()
            .map_err(|_| anyhow::anyhow!("invalid printer configuration"))?;
        let public = Printer {
            id: p.id.clone(),
            name: p.name,
            provider: p.driver.provider().into(),
            generation,
            upload: p.upload,
            start: p.start,
        };
        ensure!(
            public.valid() && !printers.contains_key(&p.id),
            "invalid or duplicate printer"
        );
        printers.insert(
            p.id,
            Machine {
                public,
                driver: p.driver,
                control: Mutex::new(()),
            },
        );
    }
    Ok(printers)
}

pub fn check(config: &Path) -> Result<()> {
    let list = printers(config, b"validation")?;
    println!("{} printers configured", list.len());
    Ok(())
}

pub fn initialize(path: &Path) -> Result<()> {
    Ledger::initialize(&path.join("receipts.db"))?;
    Ok(())
}

pub async fn run(path: &Path, config: &Path) -> Result<()> {
    let _guard = lock(path)?;
    let mut device = Device::load(path)?;
    let secret = zeroize::Zeroizing::new(fs::read(path.join("device.connect-key"))?);
    let list = printers(config, &secret)?;
    let db = path.join("receipts.db");
    ensure!(
        db.is_file(),
        "missing receipt journal, operator reconciliation required"
    );
    let farm = Farm {
        key: device.fingerprint(),
        printers: list,
        spool: Mutex::new(Spool::new(path)),
        ledger: Mutex::new(Ledger::open(&db)?),
    };
    let mut retries = 0;
    loop {
        farm.spool.lock().await.expire().await?;
        let opened = timeout(TIMEOUT, open(&mut device, &farm)).await;
        if let Ok(Ok(admission)) = opened {
            let Some(mut link) = admission else {
                eprintln!("lab access revoked");
                return Ok(());
            };
            println!("connected");
            retries = 0;
            let _ = timeout(Duration::from_secs(6 * 3600), farm.serve(&mut link)).await;
        }
        if retries == 0 {
            eprintln!("lab link offline, reconnecting");
        }
        backoff(&mut retries).await;
    }
}

async fn open(device: &mut Device, farm: &Farm) -> Result<Option<Link>> {
    let mut link = enrollment::connect(&device.identity()?, &device.credentials.route).await?;
    let mut printers: Vec<_> = farm.printers.values().map(|p| p.public.clone()).collect();
    printers.sort_by(|a, b| a.id.cmp(&b.id));
    link.send(Hello::Session {
        version: VERSION,
        printers,
        csr: device.csr()?,
    })
    .await?;
    let Admission::Approved(welcome) = link.read::<Admission>().await? else {
        return Ok(None);
    };
    ensure!(welcome.version == VERSION, "unsupported version");
    if let Some(cert) = welcome.cert {
        device.accept(cert)?;
    }
    Ok(Some(link))
}

type Action = std::result::Result<Value, &'static str>;

impl Farm {
    async fn serve(&self, link: &mut Link) -> Result<()> {
        // Dropping the connection cancels in-flight futures. An interrupted
        // provider start already has a durable unknown record before any I/O.
        let mut jobs = FuturesUnordered::new();
        let mut last_seq = 0;
        let mut last = Instant::now();
        let mut maintenance = tokio::time::interval(Duration::from_secs(300));
        loop {
            tokio::select! {
                _=tokio::time::sleep_until(last+TIMEOUT)=>anyhow::bail!("heartbeat lost"),
                _=maintenance.tick()=>{
                    if let Ok(mut spool)=self.spool.try_lock(){spool.expire().await?;}
                }
                Some(packet)=jobs.next()=>link.send(packet).await?,
                message=link.read::<Packet>()=>{
                    let packet=message?;
                    if packet.seq==0 {
                        last=Instant::now();
                        link.send(Packet{seq:0,body:Value::Null}).await?;
                        continue
                    }
                    ensure!(packet.seq>last_seq,"repeated sequence");
                    last_seq=packet.seq;
                    if jobs.len()>=24 {
                        link.send(Packet{seq:packet.seq,body:error("connect_busy")}).await?;
                    } else {
                        jobs.push(async move {
                            let body=match self.dispatch(packet.body).await {
                                Ok(value)=>success(value),Err(code)=>error(code),
                            };
                            Packet{seq:packet.seq,body}
                        });
                    }
                }
            }
        }
    }

    async fn dispatch(&self, body: Value) -> Action {
        let printer = body["printer"].as_str().ok_or("connect_invalid")?;
        let machine = self.printers.get(printer).ok_or("connect_denied")?;
        if body["fingerprint"] != self.key || body["generation"] != machine.public.generation {
            return Err("connect_stale");
        }
        let op = body["op"].as_str().ok_or("connect_invalid")?;
        match op {
            "status" => machine
                .driver
                .status()
                .await
                .map_err(|_| "connect_printer_unavailable"),
            "resolve" | "lookup" => {
                let operation = body["operation"]
                    .as_str()
                    .filter(|s| identifier(s))
                    .ok_or("connect_invalid")?;
                let _guard = machine.control.try_lock().map_err(|_| "connect_busy")?;
                let db = self.ledger.lock().await;
                if op == "resolve" {
                    db.settle(printer, operation, "resolved")
                        .map_err(|_| "connect_storage")?;
                    return Ok(json!({}));
                }
                let state = db
                    .lookup(printer, operation)
                    .map_err(|_| "connect_storage")?;
                Ok(json!({"state":state.as_deref().unwrap_or("missing")}))
            }
            "start" if machine.public.start => {
                let request = serde_json::from_value(body).map_err(|_| "connect_invalid")?;
                self.start(machine, request).await
            }
            "upload" | "block" | "stage" | "publish" if machine.public.upload => {
                self.transfer(machine, op, &body).await
            }
            _ => Err("connect_denied"),
        }
    }

    async fn transfer(&self, machine: &Machine, op: &str, body: &Value) -> Action {
        let m: Manifest = serde_json::from_value(body.clone()).map_err(|_| "connect_invalid")?;
        if !(1..=4_u64 << 30).contains(&m.size)
            || m.name.starts_with('.')
            || m.name.len() > 160
            || !m
                .name
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
            || !(m.name.ends_with(".gcode")
                || (m.name.ends_with(".3mf") && machine.public.provider == "bambu_lan"))
            || m.sha256.len() != 64
            || !m.sha256.bytes().all(|c| c.is_ascii_hexdigit())
        {
            return Err("connect_invalid");
        }
        let mut spool = self.spool.try_lock().map_err(|_| "connect_busy")?;
        match op {
            "upload" => {
                let offset = spool.begin(&m).await.map_err(|_| "connect_storage")?;
                return Ok(json!({"offset":offset}));
            }
            "block" => {
                let offset = body["offset"].as_u64().ok_or("connect_invalid")?;
                let bytes = decode(body["bytes"].as_str().ok_or("connect_invalid")?)
                    .map_err(|_| "connect_invalid")?;
                spool
                    .block(&m, offset, &bytes)
                    .await
                    .map_err(|_| "connect_storage")?;
            }
            "stage" => spool.stage(&m).await.map_err(|_| "connect_storage")?,
            "publish" => {
                let _guard = machine.control.try_lock().map_err(|_| "connect_busy")?;
                if !spool.ready(&m).await.map_err(|_| "connect_storage")? {
                    return Err("connect_conflict");
                }
                self.ledger
                    .lock()
                    .await
                    .prepare(&m)
                    .map_err(|_| "connect_conflict")?;
                let result = machine.driver.upload(&spool.file, &m.name, &m.sha256).await;
                spool.clear().await.map_err(|_| "connect_storage")?;
                result.map_err(|_| "connect_printer_unavailable")?;
                self.ledger
                    .lock()
                    .await
                    .published(&m)
                    .map_err(|_| "connect_storage")?;
            }
            _ => return Err("connect_invalid"),
        }
        Ok(json!({}))
    }

    async fn start(&self, machine: &Machine, start: Start) -> Action {
        if !identifier(&start.operation) || start.expires <= now() || start.expires > now() + 20 {
            return Err("connect_stale");
        }
        let _guard = machine.control.try_lock().map_err(|_| "connect_busy")?;
        match self
            .ledger
            .lock()
            .await
            .claim(&start)
            .map_err(|_| "connect_conflict")?
        {
            Claim::First => {}
            Claim::Repeat(state) => {
                return match state.as_str() {
                    "started" => Ok(json!({})),
                    "unknown" => Err("dispatch_outcome_unknown"),
                    _ => Err("connect_conflict"),
                };
            }
        }
        let result = machine
            .driver
            .start(
                &start.name,
                &start.sha256,
                start.plate,
                start.subtask.as_deref(),
                start.feeds.as_deref(),
                start.expires,
            )
            .await;
        let (state, response) = match result {
            Ok(()) => ("started", Ok(json!({}))),
            Err(e) if e.is::<StartRefused>() => ("rejected", Err("printer_not_ready")),
            Err(_) => return Err("dispatch_outcome_unknown"),
        };
        self.ledger
            .lock()
            .await
            .settle(&start.printer, &start.operation, state)
            .map_err(|_| "dispatch_outcome_unknown")?;
        response
    }
}

/// Only for recovering an old authority after re-pairing. This command never
/// contacts a printer or dismisses the vault's independent dispatch lease.
pub fn reconcile(
    path: &Path,
    printer: Option<String>,
    operation: Option<String>,
    verified: bool,
) -> Result<()> {
    let _guard = lock(path)?;
    let ledger = Ledger::open(&path.join("receipts.db"))?;
    match (printer, operation, verified) {
        (None, None, false) => {
            for (printer, operation) in ledger.pending()? {
                println!("{printer} {operation}");
            }
            Ok(())
        }
        (Some(printer), Some(operation), true) => {
            ensure!(
                ledger.lookup(&printer, &operation)?.as_deref() == Some("unknown"),
                "no matching uncertain start"
            );
            ledger.settle(&printer, &operation, "resolved")
        }
        _ => anyhow::bail!(
            "resolution requires --printer, --operation and --verified after physical verification"
        ),
    }
}
