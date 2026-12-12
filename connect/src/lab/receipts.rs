//! A local write-ahead record for irreversible printer I/O. The ledger lives
//! across connections, process restarts and credential changes.
use anyhow::{Result, ensure};
use rusqlite::{Connection, OptionalExtension, params};
use std::path::Path;

use super::{Manifest, Start};

pub struct Ledger(Connection);

#[derive(Debug, PartialEq)]
pub enum Claim {
    First,
    Repeat(String),
}

impl Ledger {
    pub fn initialize(path: &Path) -> Result<()> {
        if path.try_exists()? {
            Self::open(path)?;
            return Ok(());
        }
        let db = Connection::open(path)?;
        db.execute_batch(
            "
            PRAGMA synchronous=FULL;
            BEGIN IMMEDIATE;
            CREATE TABLE uploads(
                name TEXT PRIMARY KEY NOT NULL,
                printer TEXT NOT NULL, generation TEXT NOT NULL, digest TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('publishing','published'))
            );
            CREATE TABLE starts(
                operation TEXT PRIMARY KEY NOT NULL, printer TEXT NOT NULL, request TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('unknown','started','rejected','resolved'))
            );
            CREATE UNIQUE INDEX unresolved ON starts(printer) WHERE state='unknown';
            PRAGMA user_version=1;
            COMMIT;
        ",
        )?;
        Ok(())
    }

    pub fn open(path: &Path) -> Result<Self> {
        // Never recreate an empty or damaged journal on restart. That could
        // discard the only evidence of a start with an unknown outcome.
        let db = Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        db.execute_batch("PRAGMA synchronous=FULL;")?;
        let version: i64 = db.query_row("PRAGMA user_version", [], |row| row.get(0))?;
        let tables:i64=db.query_row("SELECT count(*) FROM sqlite_schema WHERE (type='table' AND name IN ('uploads','starts')) OR (type='index' AND name='unresolved')",[],|row|row.get(0))?;
        ensure!(
            version == 1 && tables == 3,
            "invalid receipt journal, operator reconciliation required"
        );
        let check: String = db.query_row("PRAGMA quick_check(1)", [], |row| row.get(0))?;
        ensure!(
            check == "ok",
            "damaged receipt journal, operator reconciliation required"
        );
        Ok(Self(db))
    }

    pub fn prepare(&self, manifest: &Manifest) -> Result<()> {
        self.0.execute(
            "INSERT INTO uploads VALUES(?1,?2,?3,?4,'publishing')",
            params![
                manifest.name,
                manifest.printer,
                manifest.generation,
                manifest.sha256
            ],
        )?;
        Ok(())
    }

    pub fn published(&self, manifest: &Manifest) -> Result<()> {
        ensure!(
            self.0.execute(
                "UPDATE uploads SET state='published' WHERE name=?1 AND state='publishing'",
                [&manifest.name]
            )? == 1,
            "missing publish intent"
        );
        Ok(())
    }

    pub fn lookup(&self, printer: &str, operation: &str) -> Result<Option<String>> {
        Ok(self
            .0
            .query_row(
                "SELECT state FROM starts WHERE printer=?1 AND operation=?2",
                [printer, operation],
                |row| row.get(0),
            )
            .optional()?)
    }

    pub fn claim(&mut self, start: &Start) -> Result<Claim> {
        let tx = self.0.transaction()?;
        let key = start.request_key()?;
        let previous: Option<(String, String)> = tx
            .query_row(
                "SELECT request,state FROM starts WHERE operation=?1",
                [&start.operation],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        if let Some((request, state)) = previous {
            ensure!(request == key, "operation reused");
            return Ok(Claim::Repeat(state));
        }
        let verified:bool=tx.query_row("SELECT EXISTS(SELECT 1 FROM uploads WHERE name=?1 AND printer=?2 AND generation=?3 AND digest=?4 AND state='published')",
            params![start.name,start.printer,start.generation,start.sha256], |row|row.get(0))?;
        ensure!(verified, "no matching upload");
        // Commit uncertainty BEFORE submission. A crash here must never let a
        // new operation overtake an unconfirmed physical start.
        tx.execute(
            "INSERT INTO starts VALUES(?1,?2,?3,'unknown')",
            params![start.operation, start.printer, key],
        )?;
        tx.commit()?;
        Ok(Claim::First)
    }

    pub fn settle(&self, printer: &str, operation: &str, state: &str) -> Result<()> {
        let changed = self.0.execute(
            "UPDATE starts SET state=?1 WHERE operation=?2 AND printer=?3 AND state='unknown'",
            [state, operation, printer],
        )?;
        ensure!(changed == 1 || state == "resolved", "unsettled start");
        Ok(())
    }
}

impl Ledger {
    pub fn pending(&self) -> Result<Vec<(String, String)>> {
        let mut query = self.0.prepare(
            "SELECT printer, operation FROM starts WHERE state='unknown' ORDER BY printer",
        )?;
        let rows = query.query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?;
        Ok(rows.collect::<rusqlite::Result<_>>()?)
    }
}
