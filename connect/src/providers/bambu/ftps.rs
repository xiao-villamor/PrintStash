use super::{super::MAX_FILE, Config};
use anyhow::{Context, Result, bail, ensure};
use sha2::{Digest, Sha256};
use tokio::{
    fs::File,
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::TcpStream,
};
use tokio_rustls::{TlsConnector, client::TlsStream, rustls::pki_types::ServerName};

type Secure = TlsStream<TcpStream>;

pub(super) struct Session {
    control: BufReader<Secure>,
    connector: TlsConnector,
    serial: ServerName<'static>,
}

impl Session {
    pub(super) async fn connect(config: &Config) -> Result<Self> {
        // Scope the session cache to this one control connection. Bambu
        // requires a data connection to resume its authenticated TLS session.
        let connector = config.tls(true).await?;
        let serial = ServerName::try_from(config.serial.clone())?;
        let tcp = TcpStream::connect((config.host, config.ftps_port)).await?;
        let control = BufReader::new(connector.connect(serial.clone(), tcp).await?);
        let mut session = Session {
            control,
            connector,
            serial,
        };
        session.expect(220).await?;
        session.command("USER bblp", 331).await?;
        session
            .command(&format!("PASS {}", config.access_code), 230)
            .await?;
        session.command("PBSZ 0", 200).await?;
        session.command("PROT P", 200).await?;
        session.command("TYPE I", 200).await?;
        Ok(session)
    }

    async fn reply(&mut self) -> Result<(u16, String)> {
        let mut text = String::new();
        (&mut self.control).take(2048).read_line(&mut text).await?;
        ensure!(
            text.ends_with("\r\n") && text.as_bytes().get(3) == Some(&b' '),
            "invalid FTPS reply"
        );
        let code = text.get(..3).context("invalid FTPS code")?.parse()?;
        Ok((code, text))
    }

    async fn expect(&mut self, expected: u16) -> Result<()> {
        ensure!(self.reply().await?.0 == expected, "unexpected FTPS reply");
        Ok(())
    }

    async fn send(&mut self, cmd: &str) -> Result<(u16, String)> {
        let stream = self.control.get_mut();
        stream.write_all(format!("{cmd}\r\n").as_bytes()).await?;
        stream.flush().await?;
        self.reply().await
    }

    async fn command(&mut self, cmd: &str, expected: u16) -> Result<()> {
        ensure!(self.send(cmd).await?.0 == expected, "FTPS command failed");
        Ok(())
    }

    pub(super) async fn exists(&mut self, name: &str) -> Result<bool> {
        match self.send(&format!("SIZE /cache/{name}")).await?.0 {
            213 => Ok(true),
            550 => Ok(false),
            _ => bail!("cannot establish remote file presence"),
        }
    }

    async fn data(&mut self, transfer: &str) -> Result<Secure> {
        let (code, reply) = self.send("PASV").await?;
        ensure!(code == 227, "passive FTPS unavailable");
        let port = passive_port(&reply)?;
        let peer = self.control.get_ref().get_ref().0.peer_addr()?.ip();
        let tcp = TcpStream::connect((peer, port)).await?;
        let (code, _) = self.send(transfer).await?;
        ensure!(matches!(code, 125 | 150), "FTPS transfer refused");
        Ok(self.connector.connect(self.serial.clone(), tcp).await?)
    }

    pub(super) async fn publish(&mut self, mut file: File, name: &str, digest: &str) -> Result<()> {
        // A dropped transfer must never leave a printable partial artifact at
        // the approved path. Only rename after a complete FTPS readback.
        let stage = format!(".{name}.{:016x}.uploading", getrandom::u64()?);
        let mut data = self.data(&format!("STOR /cache/{stage}")).await?;
        tokio::io::copy(&mut file, &mut data).await?;
        data.shutdown().await?;
        drop(data);
        self.expect(226).await?;
        self.verify(&stage, digest).await?;
        ensure!(!self.exists(name).await?, "filename occupied");
        self.command(&format!("RNFR /cache/{stage}"), 350).await?;
        self.command(&format!("RNTO /cache/{name}"), 250).await
    }

    pub(super) async fn verify(&mut self, name: &str, sha256: &str) -> Result<()> {
        let mut data = self.data(&format!("RETR /cache/{name}")).await?;
        let mut digest = Sha256::new();
        let mut buffer = vec![0; 32768];
        let mut total = 0;
        loop {
            let count = data.read(&mut buffer).await?;
            if count == 0 {
                break;
            }
            total += count as u64;
            ensure!(total <= MAX_FILE, "oversize file");
            digest.update(&buffer[..count]);
        }
        self.expect(226).await?;
        ensure!(
            total > 0 && format!("{:x}", digest.finalize()) == sha256,
            "file changed"
        );
        Ok(())
    }
}

fn passive_port(reply: &str) -> Result<u16> {
    // A PASV reply may advertise a different IP behind NAT. Only the
    // authenticated control peer may receive a data connection.
    let fields = reply
        .split_once('(')
        .and_then(|(_, tuple)| tuple.split_once(')'))
        .context("invalid passive address")?
        .0;
    let numbers = fields
        .split(',')
        .map(str::parse::<u8>)
        .collect::<Result<Vec<_>, _>>()?;
    let [_, _, _, _, hi, lo] = numbers[..] else {
        bail!("invalid passive tuple")
    };
    let port = u16::from_be_bytes([hi, lo]);
    ensure!(port >= 1024, "invalid passive port");
    Ok(port)
}

#[test]
fn passive_address_only_contributes_unprivileged_port() {
    assert_eq!(passive_port("227 host (192,0,2,1,4,0)").unwrap(), 1024);
    for text in ["227 (127,0,0,1,3,255)", "227 (0,0,0,0,256,1)", "227 (0,0)"] {
        assert!(passive_port(text).is_err());
    }
}
