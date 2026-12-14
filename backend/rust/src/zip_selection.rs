//! Read a caller-validated DEFLATE selection without publishing files.
use std::{
    fmt::Write as _,
    fs::File,
    io::{BufReader, Error, ErrorKind, Read},
    path::Path,
};

use sha2::{Digest, Sha256};
use zip::{CompressionMethod, ZipArchive};

const CHUNK: usize = 1024 * 1024;

pub struct SelectedMember {
    pub index: usize,
    pub name: String,
    pub size: u64,
    pub compressed_size: u64,
    pub crc32: u32,
}

pub struct SelectionLimits {
    pub entries: usize,
    pub entry_bytes: u64,
    pub total_bytes: u64,
}

fn invalid(message: &str) -> Error {
    Error::new(ErrorKind::InvalidData, message)
}

pub fn verify_selection<E: From<Error>>(
    path: &Path,
    members: &[SelectedMember],
    limits: SelectionLimits,
    mut checkpoint: impl FnMut() -> Result<(), E>,
) -> Result<Vec<String>, E> {
    checkpoint()?;
    let source = BufReader::new(File::open(path)?);
    let mut archive = ZipArchive::new(source).map_err(Error::from)?;
    if archive.len() > limits.entries
        || members.len() > archive.len()
        || members
            .windows(2)
            .any(|pair| pair[0].index >= pair[1].index)
    {
        return Err(invalid("invalid ZIP selection order or count").into());
    }
    let mut total = 0u64;
    let mut buffer = vec![0; CHUNK];
    let mut hashes = Vec::with_capacity(members.len());
    for expected in members {
        checkpoint()?;
        let mut entry = archive.by_index(expected.index).map_err(Error::from)?;
        if !entry.is_file()
            || entry.compression() != CompressionMethod::Deflated
            || entry.name().map_err(Error::from)?.as_ref() != expected.name.as_str()
            || entry.size() != expected.size
            || entry.compressed_size() != expected.compressed_size
            || entry.crc32() != expected.crc32
        {
            return Err(invalid("ZIP entry disagrees with the validated selection").into());
        }
        total = total
            .checked_add(expected.size)
            .filter(|&size| size <= limits.total_bytes)
            .ok_or_else(|| invalid("ZIP selection exceeds total byte limit"))?;
        if expected.size > limits.entry_bytes {
            return Err(invalid("ZIP selected entry exceeds byte limit").into());
        }
        let mut written = 0;
        let mut digest = Sha256::new();
        loop {
            checkpoint()?;
            let count = entry.read(&mut buffer)?;
            if count == 0 {
                break;
            }
            written += count as u64;
            if written > expected.size {
                return Err(invalid("ZIP selected entry exceeds declared size").into());
            }
            digest.update(&buffer[..count]);
        }
        if written != expected.size {
            return Err(invalid("ZIP selected entry size changed").into());
        }
        let mut hex = String::with_capacity(64);
        for byte in digest.finalize() {
            write!(hex, "{byte:02x}").expect("writing to a String cannot fail");
        }
        hashes.push(hex);
    }
    Ok(hashes)
}
