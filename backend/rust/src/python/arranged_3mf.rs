//! Several sources in one 3MF: measure each one, then write them arranged.
//! Refusals raise `Canonical3mfError(class, code)`, as `canonical_3mf` does.
use std::fs::{File, OpenOptions};
use std::io::{BufReader, BufWriter, Write};
use std::path::PathBuf;
use std::time::Duration;

use printstash_3mf::{
    Affine, ArrangedPart, Budget, Control, Coordinates, ExportError, Limits, PartName, Scene,
    bounds, read_scene, read_stl, write_arranged,
};
use pyo3::prelude::*;

use super::{Canonical3mfFailure as Failure, CappedOutput, detached, stl_bytes};

/// Python adapters refuse a module whose contract differs.
pub(super) const ABI: u32 = 1;

type Bounds = ([f64; 3], [f64; 3]);

enum Format {
    Stl,
    ThreeMf,
}

struct Source {
    path: PathBuf,
    format: Format,
}

impl Source {
    fn new(path: PathBuf, format: &str) -> Result<Self, Failure> {
        let format = match format {
            "stl" => Format::Stl,
            "3mf" => Format::ThreeMf,
            other => return Err(Failure::Misuse(format!("unknown source format {other:?}"))),
        };
        Ok(Self { path, format })
    }

    fn read(&self, budget: Budget, control: &Control) -> Result<(Scene, Coordinates), ExportError> {
        let input = File::open(&self.path)?;
        match self.format {
            Format::Stl => read_stl(&stl_bytes(&input)?, budget, control),
            Format::ThreeMf => {
                let scene = read_scene(BufReader::new(input), budget, control)?;
                Ok((scene, Coordinates::Float64))
            }
        }
    }
}

fn operation(
    max_faces: usize,
    max_xml_bytes: u64,
    max_memory_bytes: usize,
    timeout_ns: u64,
) -> Result<(Budget, Control), Failure> {
    let budget = Budget::new(max_faces, max_xml_bytes)
        .map_err(|_| Failure::Misuse("budget out of range".into()))?;
    let limits = Limits::default()
        .with_max_memory(max_memory_bytes)
        .with_timeout(Duration::from_nanos(timeout_ns));
    Ok((budget, Control::new(limits)))
}

/// The bounds, in millimetres, of everything `source` places.
#[pyfunction]
#[pyo3(signature = (source, source_format, *, max_faces, max_xml_bytes, max_memory_bytes, timeout_ns))]
pub(super) fn mesh_bounds(
    py: Python<'_>,
    source: PathBuf,
    source_format: String,
    max_faces: usize,
    max_xml_bytes: u64,
    max_memory_bytes: usize,
    timeout_ns: u64,
) -> PyResult<Bounds> {
    let measured = detached(py, move || -> Result<Bounds, Failure> {
        let (budget, control) = operation(max_faces, max_xml_bytes, max_memory_bytes, timeout_ns)?;
        let (scene, _) = Source::new(source, &source_format)?.read(budget, &control)?;
        Ok(bounds(&scene, &control).map_err(ExportError::from)?)
    })?;
    Ok(measured?)
}

/// Write `parts`, each `(source, format, name, copies)` with one row-major 3x4
/// transform per copy, as one package at `destination`, which must not exist
/// yet and never grows past `max_output_bytes`. Returns the objects, build
/// items and placed triangles written. A refusal leaves no destination file.
#[pyfunction]
#[pyo3(signature = (destination, parts, *, max_faces, max_xml_bytes, max_memory_bytes, max_output_bytes, timeout_ns))]
#[allow(clippy::too_many_arguments)]
pub(super) fn arranged_3mf(
    py: Python<'_>,
    destination: PathBuf,
    parts: Vec<(PathBuf, String, String, Vec<Affine>)>,
    max_faces: usize,
    max_xml_bytes: u64,
    max_memory_bytes: usize,
    max_output_bytes: u64,
    timeout_ns: u64,
) -> PyResult<(usize, usize, u64)> {
    let written = detached(py, move || -> Result<_, Failure> {
        let (budget, control) = operation(max_faces, max_xml_bytes, max_memory_bytes, timeout_ns)?;
        let mut sources = Vec::with_capacity(parts.len());
        let mut arranged = Vec::with_capacity(parts.len());
        for (path, format, name, copies) in parts {
            sources.push(Source::new(path, &format)?);
            let name = PartName::new(&name)
                .ok_or_else(|| Failure::Misuse(format!("invalid part name {name:?}")))?;
            arranged.push(ArrangedPart { name, copies });
        }
        if arranged.iter().all(|part| part.copies.is_empty()) {
            return Err(Failure::Misuse("nothing is placed".into()));
        }
        let output = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&destination)?;
        let result = (|| {
            let mut sink = BufWriter::new(CappedOutput {
                inner: &output,
                remaining: max_output_bytes,
            });
            let read = |index: usize| sources[index].read(budget, &control);
            let written = write_arranged(&arranged, read, &mut sink, budget, &control)?;
            sink.flush()?;
            drop(sink);
            output.sync_all()?;
            Ok(written)
        })();
        if result.is_err() {
            // Best effort: the caller's workspace is discarded with the job.
            let _ = std::fs::remove_file(&destination);
        }
        result
    })?;
    let written = written?;
    Ok((written.objects, written.items, written.triangles))
}
