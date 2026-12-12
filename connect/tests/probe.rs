use std::{
    fs,
    io::{BufRead, BufReader},
    path::Path,
    process::{Child, Command, Stdio},
};

fn cli() -> Command {
    Command::new(env!("CARGO_BIN_EXE_printstash-connect"))
}

fn site() -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    let status = cli()
        .arg("init")
        .arg(dir.path().join("site"))
        .status()
        .unwrap();
    assert!(status.success());
    dir
}

#[test]
fn existing_keys_survive_init() {
    let dir = site();
    let path = dir.path().join("site");
    let key = path.join("agent/identity.connect-key");
    let original = fs::read(&key).unwrap();
    assert!(
        !cli()
            .arg("init")
            .arg(path)
            .output()
            .unwrap()
            .status
            .success()
    );
    assert_eq!(fs::read(key).unwrap(), original);
}

#[test]
fn credentials_are_private_per_role() {
    let dir = site();
    let mut keys = std::collections::HashSet::new();
    for role in ["agent", "gateway", "relay"] {
        let path = dir.path().join("site").join(role);
        let key = path.join("identity.connect-key");
        assert!(keys.insert(fs::read(&key).unwrap()));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            for file in [path, key] {
                assert_eq!(file.metadata().unwrap().permissions().mode() & 0o077, 0);
            }
        }
    }
}

struct Relay(Child);

impl Drop for Relay {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn relay(site: &Path) -> (Relay, String) {
    let mut server = Relay(
        cli()
            .arg("relay")
            .arg(site.join("relay"))
            .arg("127.0.0.1:0")
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let line = BufReader::new(server.0.stdout.take().unwrap())
        .lines()
        .next()
        .unwrap()
        .unwrap();
    (server, line.strip_prefix("listening ").unwrap().to_owned())
}

fn probe(site: &Path, addr: &str, first: &str, second: &str) {
    let peer = cli()
        .arg(first)
        .arg(site.join(first))
        .arg(addr)
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let result = cli()
        .arg(second)
        .arg(site.join(second))
        .arg(addr)
        .stdout(Stdio::piped())
        .spawn()
        .unwrap()
        .wait_with_output()
        .unwrap();
    let other = peer.wait_with_output().unwrap();
    for output in [result, other] {
        assert!(output.status.success());
        assert_eq!(output.stdout, b"authenticated round trip complete\n");
    }
}

#[test]
fn round_trip() {
    let dir = site();
    let path = dir.path().join("site");
    let (_relay, addr) = relay(&path);
    probe(&path, &addr, "agent", "gateway");
}

#[test]
fn relay_accepts_next_probe() {
    let dir = site();
    let path = dir.path().join("site");
    let (_relay, addr) = relay(&path);
    for _ in 0..3 {
        probe(&path, &addr, "gateway", "agent");
    }
}

#[test]
fn unrelated_site_is_rejected() {
    let dir = site();
    let other = site();
    let (_relay, addr) = relay(&dir.path().join("site"));
    let result = cli()
        .arg("agent")
        .arg(other.path().join("site/agent"))
        .arg(addr)
        .output()
        .unwrap();
    assert!(!result.status.success());
    assert!(result.stdout.is_empty());
    assert!(String::from_utf8_lossy(&result.stderr).contains("relay TLS"));
}
