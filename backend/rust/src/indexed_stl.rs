//! Prototype for direct indexed binary STL decoding.
use std::{
    collections::{HashMap, hash_map::Entry},
    fs::File,
    io::{Error, ErrorKind, Read},
    path::Path,
    time::Instant,
};

#[cfg(unix)]
use std::os::unix::fs::MetadataExt;

use crate::weld::coordinate;

const HEADER_BYTES: usize = 84;
const RECORD_BYTES: usize = 50;
const CHUNK_FACETS: usize = 8192;

pub struct BinaryStlLimits {
    pub source_bytes: u64,
    pub faces: usize,
    pub deadline: Instant,
}

pub struct IndexedStl {
    pub vertices: Vec<[f64; 3]>,
    pub corners: Vec<i64>,
    // Measurements use the first representative. Exact source corners remain
    // recoverable for output that uses positions before the measurement weld.
    pub overrides: Vec<(usize, [f64; 3])>,
}

fn invalid(message: &str) -> Error {
    Error::new(ErrorKind::InvalidData, message)
}

pub fn visit_binary_stl(
    path: &Path,
    limits: &BinaryStlLimits,
    mut corner: impl FnMut([f64; 3]),
) -> std::io::Result<()> {
    let mut stream = File::open(path)?;
    let source = stream.metadata()?;
    let mut header = [0; HEADER_BYTES];
    stream.read_exact(&mut header)?;
    let faces = u32::from_le_bytes(header[80..84].try_into().unwrap()) as usize;
    if faces == 0 || source.len() != HEADER_BYTES as u64 + RECORD_BYTES as u64 * faces as u64 {
        return Err(invalid("not an exact binary STL"));
    }
    if faces > limits.faces || source.len() > limits.source_bytes {
        return Err(invalid("binary STL exceeds read limits"));
    }
    let mut buffer = vec![0; RECORD_BYTES * faces.min(CHUNK_FACETS)];
    for offset in (0..faces).step_by(CHUNK_FACETS) {
        if Instant::now() >= limits.deadline {
            return Err(Error::new(ErrorKind::TimedOut, "binary STL read deadline"));
        }
        let bytes = RECORD_BYTES * (faces - offset).min(CHUNK_FACETS);
        stream.read_exact(&mut buffer[..bytes])?;
        for facet in buffer[..bytes].chunks_exact(RECORD_BYTES) {
            for vertex in facet[12..48].chunks_exact(12) {
                let point = std::array::from_fn(|i| {
                    let start = i * 4;
                    f32::from_le_bytes(vertex[start..start + 4].try_into().unwrap()) as f64
                });
                if !point.iter().all(|value| value.is_finite()) {
                    return Err(invalid("non-finite binary STL vertex"));
                }
                corner(point);
            }
        }
    }
    let after = stream.metadata()?;
    let changed = source.len() != after.len() || source.modified()? != after.modified()?;
    #[cfg(unix)]
    let changed =
        changed || (source.ctime(), source.ctime_nsec()) != (after.ctime(), after.ctime_nsec());
    if changed {
        return Err(invalid("binary STL changed during the scan"));
    }
    Ok(())
}

pub fn indexed_binary_stl(path: &Path, limits: &BinaryStlLimits) -> std::io::Result<IndexedStl> {
    let mut result = IndexedStl {
        vertices: Vec::<[f64; 3]>::new(),
        corners: Vec::new(),
        overrides: Vec::new(),
    };
    let mut keys = HashMap::new();
    visit_binary_stl(path, limits, |point| {
        let id = match keys.entry(point.map(coordinate)) {
            Entry::Occupied(entry) => {
                let id = *entry.get();
                if point.map(f64::to_bits) != result.vertices[id as usize].map(f64::to_bits) {
                    result.overrides.push((result.corners.len(), point));
                }
                id
            }
            Entry::Vacant(entry) => {
                let id = result.vertices.len() as i64;
                result.vertices.push(point);
                entry.insert(id);
                id
            }
        };
        result.corners.push(id);
    })?;
    Ok(result)
}
