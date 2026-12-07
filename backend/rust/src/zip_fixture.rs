//! Verify or stage every member of a bounded synthetic DEFLATE fixture.
//! The destination, when present, is a caller-owned empty scratch directory.
//! Completed members remain in that directory on error.
use std::{
    fs::File,
    io::{BufReader, Error, ErrorKind, Read, Write},
    path::Path,
};

use tempfile::NamedTempFile;
use zip::{CompressionMethod, ZipArchive};

const CHUNK: usize = 1024 * 1024;
const MAX_ENTRIES: usize = 128;
const MAX_TOTAL: u64 = 256 * CHUNK as u64;
const MAX_ENTRY: u64 = 8 * CHUNK as u64;

fn invalid(message: &str) -> Error {
    Error::new(ErrorKind::InvalidData, message)
}

pub fn visit_fixture(path: &Path, destination: Option<&Path>) -> std::io::Result<u64> {
    let source = BufReader::new(File::open(path)?);
    let mut archive = ZipArchive::new(source)?;
    if archive.len() > MAX_ENTRIES {
        return Err(invalid("too many fixture entries"));
    }
    let mut buffer = vec![0; CHUNK];
    let mut total = 0;
    for index in 0..archive.len() {
        let mut entry = archive.by_index(index)?;
        let size = entry.size();
        if !entry.is_file() || entry.compression() != CompressionMethod::Deflated {
            return Err(invalid("unexpected fixture entry"));
        }
        if size > MAX_ENTRY || total + size > MAX_TOTAL {
            return Err(invalid("fixture size exceeds the limit"));
        }
        let mut output = destination.map(NamedTempFile::new_in).transpose()?;
        let mut written = 0;
        loop {
            let count = entry.read(&mut buffer)?;
            if count == 0 {
                break;
            }
            written += count as u64;
            if written > size {
                return Err(invalid("fixture entry exceeds its declared size"));
            }
            if let Some(file) = output.as_mut() {
                file.write_all(&buffer[..count])?;
            }
        }
        if written != size {
            return Err(invalid("incorrect fixture entry size"));
        }
        if let (Some(file), Some(directory)) = (output, destination) {
            file.as_file().sync_all()?;
            file.persist_noclobber(directory.join(format!("{index:03}.stl")))?;
        }
        total += written;
    }
    Ok(total)
}
