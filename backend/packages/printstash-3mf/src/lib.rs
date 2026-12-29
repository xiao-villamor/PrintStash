//! Standalone reader and canonical writer of bounded 3MF Core geometry.
//!
//! The application writes canonical 3MF packages with it ([`canonical`],
//! [`export_stl`]). Its reader also reproduces the PrintStash reference (XML
//! reader, scene measurer and the engine's global topology step) for the
//! metadata derivative's inputs: extremes in millimetres, placed triangle
//! count and volume evidence. Measurement is not used by the application yet.
//!
//! The library has no global state and no runtime dependencies beyond its
//! own crates: every operation takes its source, a [`Budget`] (the frozen
//! reference limits) and a [`Control`] (this operation's memory ceiling,
//! deadline and cancellation). A read [`Scene`] is immutable and `Send +
//! Sync`, so it can be measured on any thread or lent out without copying.
//!
//! ```no_run
//! use printstash_3mf::{Budget, Control, Limits, Topology, TopologyBudget, measure, read_scene_path};
//! use std::time::Duration;
//!
//! let control = Control::new(
//!     Limits::default()
//!         .with_max_memory(512 << 20)
//!         .with_timeout(Duration::from_secs(30)),
//! );
//! let scene = read_scene_path("model.3mf".as_ref(), Budget::default(), &control)?;
//! let topology = Topology::Global(TopologyBudget::new(1_000_000)?);
//! let measured = measure(&scene, topology, &control)?;
//! println!("{:?} mm, {:?}", measured.dimensions(), measured.volume);
//! # Ok::<(), printstash_3mf::ReadError>(())
//! ```

pub mod arranged;
pub mod canonical;
pub mod contract;
pub mod control;
pub mod error;
pub mod measure;
mod package;
mod project;
mod project_report;
pub mod scene;
mod stl;
mod topology;
mod xml;

use std::fs::File;
use std::io::{BufReader, Read, Seek};
use std::path::Path;
use std::time::Instant;

use serde_json::{Value, json};

pub use arranged::{ArrangedPart, PartName, write_arranged};
pub use canonical::{Coordinates, ExportError, Written, normalize_3mf, write_scene};
pub use contract::Budget;
pub use control::{CancelToken, Control, Interruption, Limits};
pub use error::{ErrorClass, ReadError, Reason, Result};
pub use measure::{
    Measurement, NotEvaluated, Topology, TopologyBudget, Volume, VolumeCause, bounds, measure,
};
pub use package::Inflation;
pub use project::{ProjectConversion, ProjectConversionError, convert_project};
pub use project_report::ConversionReport;
pub use scene::{Affine, ObjectType, Resource, ResourceKey, Scene};
pub use stl::{export_stl, read_stl};

/// Where time, inflation and tracked memory went, reported beside a result.
#[derive(Debug, Default, Clone, Copy)]
pub struct Telemetry {
    pub package_ms: f64,
    pub index_ms: f64,
    pub load_ms: f64,
    pub expand_ms: f64,
    pub measure_ms: f64,
    pub total_ms: f64,
    pub inflation: Inflation,
    /// The most bytes the operation's [`Control`] had reserved at once.
    pub tracked_peak_bytes: usize,
}

/// Read one 3MF package from any seekable source under `budget`.
pub fn read_scene<R: Read + Seek>(source: R, budget: Budget, control: &Control) -> Result<Scene> {
    read_scene_observed(source, budget, control, &mut Telemetry::default())
}

/// [`read_scene`] from a local file.
pub fn read_scene_path(path: &Path, budget: Budget, control: &Control) -> Result<Scene> {
    let file = File::open(path).map_err(|_| Reason::Invalid3mf)?;
    read_scene(BufReader::new(file), budget, control)
}

/// [`read_scene`], recording phases and inflation into `telemetry` whether or
/// not the read succeeds.
pub fn read_scene_observed<R: Read + Seek>(
    source: R,
    budget: Budget,
    control: &Control,
    telemetry: &mut Telemetry,
) -> Result<Scene> {
    let phase = Instant::now();
    let mut package = package::Package::open(source, budget, control)?;
    telemetry.package_ms = phase.elapsed().as_secs_f64() * 1000.0;
    let mut timings = scene::SceneTimings::default();
    let read = scene::read_scene(&mut package, budget, control, &mut timings);
    telemetry.inflation = package.inflation();
    telemetry.index_ms = timings.index_ms;
    telemetry.load_ms = timings.load_ms;
    telemetry.expand_ms = timings.expand_ms;
    telemetry.tracked_peak_bytes = control.peak_bytes();
    read
}

pub struct Outcome {
    pub result: Result<Measurement>,
    pub telemetry: Telemetry,
}

/// Read and measure one local file as a single operation: the CLI's and the
/// benchmark's entry point.
pub fn measure_path(path: &Path, budget: Budget, topology: Topology, limits: Limits) -> Outcome {
    let started = Instant::now();
    let control = Control::new(limits);
    let mut telemetry = Telemetry::default();
    let result = File::open(path)
        .map_err(|_| ReadError::from(Reason::Invalid3mf))
        .and_then(|file| {
            read_scene_observed(BufReader::new(file), budget, &control, &mut telemetry)
        })
        .and_then(|scene| {
            let phase = Instant::now();
            let measured = measure(&scene, topology, &control);
            telemetry.measure_ms = phase.elapsed().as_secs_f64() * 1000.0;
            measured
        });
    telemetry.total_ms = started.elapsed().as_secs_f64() * 1000.0;
    telemetry.tracked_peak_bytes = control.peak_bytes();
    Outcome { result, telemetry }
}

/// The volume as the versioned result spells it.
pub fn volume_json(volume: Volume) -> Value {
    match volume {
        Volume::Measured(value) => json!({"state": "measured", "value_mm3": value}),
        Volume::Unavailable(cause) => json!({"state": "unavailable", "cause": cause.code()}),
        Volume::TopologyRequired => json!({"state": "topology_required"}),
        Volume::TopologyNotEvaluated(cause) => {
            json!({"state": "topology_not_evaluated", "cause": cause.code()})
        }
    }
}

/// A refusal or interruption as the versioned result spells it.
pub fn error_json(error: &ReadError) -> Value {
    let mut refused = json!({
        "outcome": "refused",
        "class": error.class().code(),
        "reason": error.code(),
    });
    if let ReadError::UnsupportedCapability(namespace) = error {
        refused["namespace"] = json!(namespace);
    }
    refused
}

/// The versioned, small result: measures only, never per-triangle data.
pub fn outcome_json(outcome: &Outcome, memory: Memory) -> Value {
    let t = &outcome.telemetry;
    let telemetry = json!({
        "phases_ms": {
            "package": t.package_ms,
            "index": t.index_ms,
            "load": t.load_ms,
            "expand": t.expand_ms,
            "measure": t.measure_ms,
            "total": t.total_ms,
        },
        "logical_xml_bytes": t.inflation.logical_xml_bytes,
        "inflated_bytes": t.inflation.inflated_bytes,
        "part_reads": t.inflation.part_reads,
        "tracked_peak_bytes": t.tracked_peak_bytes,
        "baseline_rss_bytes": memory.baseline_rss_bytes,
        "peak_rss_bytes": memory.peak_rss_bytes,
    });
    let mut body = match &outcome.result {
        Ok(measurement) => {
            let mut ready = json!({
                "outcome": "ready",
                "bounds_min": measurement.bounds_min,
                "bounds_max": measurement.bounds_max,
                "dimensions": measurement.dimensions(),
                "triangle_count": measurement.triangle_count,
                "instances": measurement.instances,
                "resources": measurement.resources,
                "unique_vertices": measurement.unique_vertices,
                "unique_faces": measurement.unique_faces,
                "volume": volume_json(measurement.volume),
            });
            if let Some(welded) = measurement.welded_vertices {
                ready["welded_vertices"] = json!(welded);
            }
            ready
        }
        Err(error) => error_json(error),
    };
    body["contract"] = json!(contract::CONTRACT);
    body["reader"] = json!("rust-cli");
    body["telemetry"] = telemetry;
    body
}

/// Resident memory before the read and its high-water mark after it, so the
/// work's own memory can be told apart from process start-up.
#[derive(Debug, Default, Clone, Copy)]
pub struct Memory {
    pub baseline_rss_bytes: Option<u64>,
    pub peak_rss_bytes: Option<u64>,
}

/// A `/proc/self/status` field in bytes, where the platform reports it.
pub fn status_bytes(field: &str) -> Option<u64> {
    let status = std::fs::read_to_string("/proc/self/status").ok()?;
    let line = status.lines().find(|line| line.starts_with(field))?;
    let kib: u64 = line.split_whitespace().nth(1)?.parse().ok()?;
    Some(kib * 1024)
}
