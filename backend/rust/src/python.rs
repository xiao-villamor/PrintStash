use std::panic::{AssertUnwindSafe, catch_unwind};

use pyo3::{
    buffer::PyBuffer,
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::PyBytes,
};

use crate::{cover_normals, cover_spans, faces, floor_grid, topology, weld};

/// Python adapters refuse a module whose kernel contract differs from theirs.
const ABI: u32 = 2;

/// Run `work` without the GIL. A panic becomes a `RuntimeError`: PyO3's own
/// `PanicException` derives from `BaseException`, which the render path and
/// its Job handling do not treat as an ordinary failure.
fn detached<T: Send>(py: Python<'_>, work: impl FnOnce() -> T + Send) -> PyResult<T> {
    py.detach(|| catch_unwind(AssertUnwindSafe(work)))
        .map_err(|panic| {
            let message = panic
                .downcast_ref::<&str>()
                .map(|text| (*text).to_owned())
                .or_else(|| panic.downcast_ref::<String>().cloned())
                .unwrap_or_else(|| "unknown panic".to_owned());
            PyRuntimeError::new_err(format!("native kernel panicked: {message}"))
        })
}

fn invalid(error: cover_spans::InvalidInput) -> PyErr {
    PyValueError::new_err(error.0)
}

/// Prototype ZIP readers; not part of the application's module.
#[cfg(feature = "prototypes")]
mod prototypes {
    use std::path::PathBuf;

    use pyo3::{exceptions::PyOSError, prelude::*};

    use super::detached;
    use crate::{zip_fixture, zip_selection};

    #[pyfunction]
    #[pyo3(signature = (source, destination=None))]
    pub(super) fn visit_zip_fixture(
        py: Python<'_>,
        source: PathBuf,
        destination: Option<PathBuf>,
    ) -> PyResult<u64> {
        detached(py, move || {
            zip_fixture::visit_fixture(&source, destination.as_deref())
        })?
        .map_err(|error| PyOSError::new_err(error.to_string()))
    }

    #[pyfunction]
    pub(super) fn verify_zip_selection(
        py: Python<'_>,
        source: PathBuf,
        members: Vec<(usize, String, u64, u64, u32)>,
        max_entries: usize,
        max_entry_bytes: u64,
        max_total_bytes: u64,
        checkpoint: Py<PyAny>,
    ) -> PyResult<Vec<String>> {
        let members: Vec<_> = members
            .into_iter()
            .map(
                |(index, name, size, compressed_size, crc32)| zip_selection::SelectedMember {
                    index,
                    name,
                    size,
                    compressed_size,
                    crc32,
                },
            )
            .collect();
        let limits = zip_selection::SelectionLimits {
            entries: max_entries,
            entry_bytes: max_entry_bytes,
            total_bytes: max_total_bytes,
        };
        detached(py, move || {
            zip_selection::verify_selection(&source, &members, limits, || {
                Python::attach(|py| checkpoint.call0(py).map(|_| ()))
            })
        })?
    }
}

fn bytes_of<T: Copy>(values: &[T]) -> &[u8] {
    // SAFETY: plain numeric slices are viewed as their native-endian bytes.
    unsafe { std::slice::from_raw_parts(values.as_ptr().cast(), std::mem::size_of_val(values)) }
}

/// Candidate pixels of the studio floor grid; see `floor_grid::candidates`.
///
/// `screen_x`/`screen_y` (float64) and `edge_x`/`edge_y` (float32) are the
/// reference's per-column and per-row vectors. Returns native-endian bytes:
/// indices (u32), radial x and y (f64), edge fade (f32) and lines (f64).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn floor_grid_candidates<'py>(
    py: Python<'py>,
    rgba: PyBuffer<u8>,
    screen_x: PyBuffer<f64>,
    screen_y: PyBuffer<f64>,
    edge_x: PyBuffer<f32>,
    edge_y: PyBuffer<f32>,
    origin: (f64, f64),
    right: (f64, f64),
    up: (f64, f64),
    footprint_center: (f64, f64),
    radius: (f64, f64),
    cell: f64,
    pixel: (f64, f64),
) -> PyResult<[Bound<'py, PyBytes>; 5]> {
    let width = screen_x.item_count();
    let height = screen_y.item_count();
    let pixels = width
        .checked_mul(height)
        .filter(|&count| count <= u32::MAX as usize)
        .ok_or_else(|| PyValueError::new_err("floor grid frame is too large"))?;
    let frame_address = contiguous(&rgba, pixels * 4, false)?;
    let sx = contiguous(&screen_x, width, false)?;
    let sy = contiguous(&screen_y, height, false)?;
    let ex = contiguous(&edge_x, width, false)?;
    let ey = contiguous(&edge_y, height, false)?;
    let frame = floor_grid::GridFrame {
        origin: origin.into(),
        right: right.into(),
        up: up.into(),
        footprint_center: footprint_center.into(),
        radius: radius.into(),
        cell,
        pixel: pixel.into(),
    };
    let found = detached(py, move || {
        // SAFETY: contiguity and lengths were checked; the exporters keep the
        // buffers alive while the PyBuffer handles are held. Read only.
        let (frame_bytes, axes) = unsafe {
            (
                std::slice::from_raw_parts(frame_address as *const u8, pixels * 4),
                floor_grid::GridAxes {
                    screen_x: std::slice::from_raw_parts(sx as *const f64, width),
                    screen_y: std::slice::from_raw_parts(sy as *const f64, height),
                    edge_x: std::slice::from_raw_parts(ex as *const f32, width),
                    edge_y: std::slice::from_raw_parts(ey as *const f32, height),
                },
            )
        };
        floor_grid::candidates(&frame, &axes, |pixel| frame_bytes[pixel * 4 + 3])
    })?;
    drop((rgba, screen_x, screen_y, edge_x, edge_y));
    Ok([
        PyBytes::new(py, bytes_of(&found.index)),
        PyBytes::new(py, bytes_of(&found.radial_x)),
        PyBytes::new(py, bytes_of(&found.radial_y)),
        PyBytes::new(py, bytes_of(&found.edge_fade)),
        PyBytes::new(py, bytes_of(&found.lines)),
    ])
}

fn contiguous<T: pyo3::buffer::Element>(
    buffer: &PyBuffer<T>,
    items: usize,
    writable: bool,
) -> PyResult<usize> {
    if !buffer.is_c_contiguous() || buffer.item_count() != items || (writable && buffer.readonly())
    {
        return Err(PyValueError::new_err(
            "cover buffers must be contiguous with declared sizes",
        ));
    }
    Ok(buffer.buf_ptr() as usize)
}

/// Candidate spans of a face block, as `cover_spans::spans` (one row per face row).
///
/// `bounds` holds `[x0, x1, y0, y1]` (int32) per face; `spans` is the
/// writable `(rows, 4)` uint32 output. Returns the number of rows written.
#[pyfunction]
#[pyo3(name = "cover_spans")]
fn cover_block_spans(
    py: Python<'_>,
    triangles: PyBuffer<f32>,
    bounds: PyBuffer<i32>,
    spans: PyBuffer<u32>,
) -> PyResult<usize> {
    let faces = bounds.item_count() / 4;
    let rows = spans.item_count() / 4;
    let tri = contiguous(&triangles, faces * 9, false)?;
    let bnd = contiguous(&bounds, faces * 4, false)?;
    let out = contiguous(&spans, rows * 4, true)?;
    let written = detached(py, move || {
        // SAFETY: contiguity and lengths were checked and `spans` is writable;
        // the PyBuffer handles keep every buffer alive until they are dropped.
        let (triangles, bounds, spans) = unsafe {
            (
                std::slice::from_raw_parts(tri as *const [[f32; 3]; 3], faces),
                std::slice::from_raw_parts(bnd as *const [i32; 4], faces),
                std::slice::from_raw_parts_mut(out as *mut cover_spans::Span, rows),
            )
        };
        cover_spans::spans(triangles, bounds, spans)
    })?;
    drop((triangles, bounds, spans));
    written.map_err(invalid)
}

/// One bounded depth call of the STL cover callback, followed by the sorted
/// hits and their unit normals (see `cover_normals::ordered_normals`).
///
/// Same buffers and invariants as `cover_spans::depth`; `normals` is the block's
/// float64 `(faces, 3, 3)` corner normals. Returns (pixels u32, normals f64).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn cover_depth_normals<'py>(
    py: Python<'py>,
    triangles: PyBuffer<f32>,
    denominators: PyBuffer<f32>,
    spans: PyBuffer<u32>,
    width: usize,
    depth: PyBuffer<f64>,
    slots: PyBuffer<i32>,
    normals: PyBuffer<f64>,
    capacity: usize,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let faces = denominators.item_count();
    let rows = spans.item_count() / 4;
    let image = depth.item_count();
    let tri = contiguous(&triangles, faces * 9, false)?;
    let den = contiguous(&denominators, faces, false)?;
    let spn = contiguous(&spans, rows * 4, false)?;
    let dep = contiguous(&depth, image, true)?;
    let slt = contiguous(&slots, image, true)?;
    let nrm = contiguous(&normals, faces * 9, false)?;
    if capacity == 0
        || capacity > image
        || image > i32::MAX as usize
        || width == 0
        || !image.is_multiple_of(width)
    {
        return Err(PyValueError::new_err("invalid cover depth capacity"));
    }
    let call = DepthCall {
        tri,
        den,
        spn,
        dep,
        slt,
        faces,
        rows,
        width,
        image,
        capacity,
    };
    let resolved = detached(py, move || {
        // SAFETY: see `DepthCall::resolve`.
        let (winners, weights) = unsafe { call.resolve() }?;
        // SAFETY: `normals` was checked to hold `faces` corner triples.
        let normals = unsafe { std::slice::from_raw_parts(nrm as *const [[f64; 3]; 3], faces) };
        Ok(cover_normals::ordered_normals(&winners, &weights, normals))
    })?;
    drop((triangles, denominators, spans, depth, slots, normals));
    let (pixels, unit) = resolved.map_err(invalid)?;
    Ok((
        PyBytes::new(py, bytes_of(&pixels)),
        PyBytes::new(py, bytes_of(&unit)),
    ))
}

/// Checked addresses of one depth call's buffers, held by their PyBuffers.
#[derive(Clone, Copy)]
struct DepthCall {
    tri: usize,
    den: usize,
    spn: usize,
    dep: usize,
    slt: usize,
    faces: usize,
    rows: usize,
    width: usize,
    image: usize,
    capacity: usize,
}

type Resolved = (Vec<[u32; 2]>, Vec<[f64; 3]>);

impl DepthCall {
    /// The block's winners and weights, via `cover_spans::depth`.
    ///
    /// # Safety
    /// Every address was checked by `contiguous` for its length, the depth
    /// and slot buffers are writable, and their PyBuffer handles outlive the call.
    unsafe fn resolve(self) -> Result<Resolved, cover_spans::InvalidInput> {
        let mut winners = vec![[0_u32; 2]; self.capacity];
        let mut weights = vec![[0.0_f64; 3]; self.capacity];
        let hits = unsafe {
            cover_spans::depth(
                std::slice::from_raw_parts(self.tri as *const [[f32; 3]; 3], self.faces),
                std::slice::from_raw_parts(self.den as *const f32, self.faces),
                std::slice::from_raw_parts(self.spn as *const cover_spans::Span, self.rows),
                cover_spans::DepthTarget {
                    width: self.width,
                    depth: std::slice::from_raw_parts_mut(self.dep as *mut f64, self.image),
                    slots: std::slice::from_raw_parts_mut(self.slt as *mut i32, self.image),
                    winners: &mut winners,
                    weights: &mut weights,
                },
            )?
        };
        winners.truncate(hits);
        weights.truncate(hits);
        Ok((winners, weights))
    }
}

type Vec3 = (f64, f64, f64);

#[allow(clippy::type_complexity)]
fn shader(
    params: (
        (Vec3, Vec3, Vec3, Vec3, Vec3, Vec3, Vec3),
        (f64, f64, f64, f64, f64, f64, f64),
        Vec3,
    ),
) -> cover_normals::Shader {
    let ((key, fill, half, key_colour, fill_colour, rim_colour, body), scalars, base) = params;
    let (
        ambient,
        key_strength,
        fill_strength,
        rim_strength,
        rim_power,
        specular_strength,
        specular_power,
    ) = scalars;
    cover_normals::Shader {
        key: key.into(),
        fill: fill.into(),
        half: half.into(),
        key_colour: key_colour.into(),
        fill_colour: fill_colour.into(),
        rim_colour: rim_colour.into(),
        body: body.into(),
        ambient,
        key_strength,
        fill_strength,
        rim_strength,
        rim_power,
        specular_strength,
        specular_power,
        base: base.into(),
    }
}

/// Shade unit normals to RGB bytes with the preview shader (load-time check).
#[pyfunction]
#[allow(clippy::type_complexity)]
fn preview_shade<'py>(
    py: Python<'py>,
    normals: PyBuffer<f64>,
    params: (
        (Vec3, Vec3, Vec3, Vec3, Vec3, Vec3, Vec3),
        (f64, f64, f64, f64, f64, f64, f64),
        Vec3,
    ),
) -> PyResult<Bound<'py, PyBytes>> {
    let count = normals.item_count() / 3;
    let address = contiguous(&normals, count * 3, false)?;
    let shader = shader(params);
    let rgb: Vec<[u8; 3]> = detached(py, move || {
        // SAFETY: `normals` was checked to hold `count` contiguous triples.
        let normals = unsafe { std::slice::from_raw_parts(address as *const [f64; 3], count) };
        normals.iter().map(|&n| shader.pixel(n)).collect()
    })?;
    drop(normals);
    Ok(PyBytes::new(py, bytes_of(&rgb)))
}

/// `cover_depth_normals` followed by preview shading written into `image`
/// (row-major RGB uint8 of the same pixel count). Returns the hit count.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn cover_depth_shade(
    py: Python<'_>,
    triangles: PyBuffer<f32>,
    denominators: PyBuffer<f32>,
    spans: PyBuffer<u32>,
    width: usize,
    depth: PyBuffer<f64>,
    slots: PyBuffer<i32>,
    normals: PyBuffer<f64>,
    capacity: usize,
    image: PyBuffer<u8>,
    params: (
        (Vec3, Vec3, Vec3, Vec3, Vec3, Vec3, Vec3),
        (f64, f64, f64, f64, f64, f64, f64),
        Vec3,
    ),
) -> PyResult<usize> {
    let faces = denominators.item_count();
    let rows = spans.item_count() / 4;
    let pixels_total = depth.item_count();
    let tri = contiguous(&triangles, faces * 9, false)?;
    let den = contiguous(&denominators, faces, false)?;
    let spn = contiguous(&spans, rows * 4, false)?;
    let dep = contiguous(&depth, pixels_total, true)?;
    let slt = contiguous(&slots, pixels_total, true)?;
    let nrm = contiguous(&normals, faces * 9, false)?;
    let img = contiguous(&image, pixels_total * 3, true)?;
    if capacity == 0
        || capacity > pixels_total
        || pixels_total > i32::MAX as usize
        || width == 0
        || !pixels_total.is_multiple_of(width)
    {
        return Err(PyValueError::new_err("invalid cover depth capacity"));
    }
    let shader = shader(params);
    let call = DepthCall {
        tri,
        den,
        spn,
        dep,
        slt,
        faces,
        rows,
        width,
        image: pixels_total,
        capacity,
    };
    let hits = detached(py, move || {
        // SAFETY: see `DepthCall::resolve`.
        let (winners, weights) = unsafe { call.resolve() }?;
        // SAFETY: `normals` holds `faces` corner triples and `image` is a
        // writable RGB frame of the same pixel count as the depth buffer.
        let (normals, image) = unsafe {
            (
                std::slice::from_raw_parts(nrm as *const [[f64; 3]; 3], faces),
                std::slice::from_raw_parts_mut(img as *mut [u8; 3], pixels_total),
            )
        };
        // Depth has already resolved ties and reduced each pixel to one
        // winner. Only the NumPy callback needs hits sorted by pixel.
        for (&[pixel, face], &weight) in winners.iter().zip(&weights) {
            let n = cover_normals::interpolate(weight, &normals[face as usize]);
            image[pixel as usize] = shader.pixel(n);
        }
        Ok(winners.len())
    })?;
    drop((triangles, denominators, spans, depth, slots, normals, image));
    hits.map_err(invalid)
}

/// Borrow one immutable Python bytes object for the entire scan.
#[pyfunction]
fn mesh_window(py: Python<'_>, window: &Bound<'_, PyBytes>) -> PyResult<Option<usize>> {
    let bytes = window.as_bytes();
    detached(py, || crate::mesh_window::triangle_count(bytes))
}

/// Python adapters refuse a module whose canonical 3MF contract differs.
const CANONICAL_3MF_ABI: u32 = 1;

pyo3::create_exception!(
    printstash_native,
    Canonical3mfError,
    pyo3::exceptions::PyException,
    "A source the canonical 3MF writer refused: args are (class, code)."
);

/// The marker a [`CappedOutput`] refuses with once its cap would be passed.
#[derive(Debug)]
struct OutputLimit;

impl std::fmt::Display for OutputLimit {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str("output_limit")
    }
}

impl std::error::Error for OutputLimit {}

/// A sink that refuses to grow past `remaining` bytes, so the caller can
/// reserve exactly that much disk before the conversion starts.
struct CappedOutput<W> {
    inner: W,
    remaining: u64,
}

impl<W: std::io::Write> std::io::Write for CappedOutput<W> {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        if buf.len() as u64 > self.remaining {
            return Err(std::io::Error::other(OutputLimit));
        }
        let written = self.inner.write(buf)?;
        self.remaining -= written as u64;
        Ok(written)
    }

    fn flush(&mut self) -> std::io::Result<()> {
        self.inner.flush()
    }
}

/// Why [`canonical_3mf`] wrote nothing.
enum Canonical3mfFailure {
    /// The source or its budget refused the work: the error class and code.
    Refused(&'static str, &'static str),
    /// The caller passed an argument outside the contract.
    Misuse(String),
    Io(std::io::Error),
}

impl From<std::io::Error> for Canonical3mfFailure {
    fn from(error: std::io::Error) -> Self {
        Self::Io(error)
    }
}

impl From<printstash_3mf::ExportError> for Canonical3mfFailure {
    fn from(error: printstash_3mf::ExportError) -> Self {
        use printstash_3mf::ExportError;
        match error {
            ExportError::InvalidStl => Self::Refused("invalid", error.code()),
            ExportError::Limit(read) => Self::Refused(read.class().code(), read.code()),
            ExportError::Output(io)
                if io.get_ref().is_some_and(|inner| inner.is::<OutputLimit>()) =>
            {
                Self::Refused("budget", "output_limit")
            }
            ExportError::Output(io) => Self::Io(io),
        }
    }
}

/// Write `source`, an STL (`"stl"`) or a 3MF (`"3mf"`), as a canonical 3MF
/// package at `destination`, which must not exist yet and never grows past
/// `max_output_bytes`. Returns the objects, build items and placed triangles
/// written. A refusal raises `Canonical3mfError(class, code)` and leaves no
/// destination file.
#[pyfunction]
#[pyo3(signature = (source, destination, source_format, *, max_faces, max_xml_bytes, max_memory_bytes, max_output_bytes, timeout_ns))]
#[allow(clippy::too_many_arguments)]
fn canonical_3mf(
    py: Python<'_>,
    source: std::path::PathBuf,
    destination: std::path::PathBuf,
    source_format: String,
    max_faces: usize,
    max_xml_bytes: u64,
    max_memory_bytes: usize,
    max_output_bytes: u64,
    timeout_ns: u64,
) -> PyResult<(usize, usize, u64)> {
    use std::fs::{File, OpenOptions};
    use std::io::{BufReader, BufWriter, Read, Write};

    use printstash_3mf::{Budget, Control, Limits, contract, export_stl, normalize_3mf};

    let written = detached(py, move || -> Result<_, Canonical3mfFailure> {
        let budget = Budget::new(max_faces, max_xml_bytes)
            .map_err(|_| Canonical3mfFailure::Misuse("budget out of range".into()))?;
        if source_format != "stl" && source_format != "3mf" {
            return Err(Canonical3mfFailure::Misuse(format!(
                "unknown source format {source_format:?}"
            )));
        }
        let control = Control::new(
            Limits::default()
                .with_max_memory(max_memory_bytes)
                .with_timeout(std::time::Duration::from_nanos(timeout_ns)),
        );
        let input = File::open(&source)?;
        let output = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&destination)?;
        let result = (|| {
            let mut sink = BufWriter::new(CappedOutput {
                inner: &output,
                remaining: max_output_bytes,
            });
            let written = if source_format == "stl" {
                if input.metadata()?.len() > contract::MAX_ARCHIVE_BYTES {
                    let limit = printstash_3mf::Reason::ArchiveResourceLimit;
                    return Err(Canonical3mfFailure::Refused(
                        limit.class().code(),
                        limit.code(),
                    ));
                }
                let mut bytes = Vec::new();
                (&input)
                    .take(contract::MAX_ARCHIVE_BYTES + 1)
                    .read_to_end(&mut bytes)?;
                export_stl(&bytes, &mut sink, budget, &control)?
            } else {
                normalize_3mf(BufReader::new(&input), &mut sink, budget, &control)?
            };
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
    match written {
        Ok(written) => Ok((written.objects, written.items, written.triangles)),
        Err(Canonical3mfFailure::Refused(class, code)) => {
            Err(Canonical3mfError::new_err((class, code)))
        }
        Err(Canonical3mfFailure::Misuse(message)) => Err(PyValueError::new_err(message)),
        Err(Canonical3mfFailure::Io(error)) => Err(error.into()),
    }
}

/// Python adapters refuse a module whose project conversion contract differs.
const PROJECT_CONVERSION_ABI: u32 = 2;

pyo3::create_exception!(
    printstash_native,
    ProjectConversionError,
    pyo3::exceptions::PyException,
    "A project the slicer converter refused: args are (class, code)."
);

/// Why [`convert_project`] wrote nothing.
enum ProjectFailure {
    /// The project or its budget refused the work: the error class and code.
    Refused(&'static str, &'static str),
    /// The caller passed an argument outside the contract.
    Misuse(String),
    Io(std::io::Error),
}

impl From<std::io::Error> for ProjectFailure {
    fn from(error: std::io::Error) -> Self {
        Self::Io(error)
    }
}

impl From<printstash_3mf::ProjectConversionError> for ProjectFailure {
    fn from(error: printstash_3mf::ProjectConversionError) -> Self {
        use printstash_3mf::ProjectConversionError as Error;
        use zip::result::ZipError;
        match error {
            Error::Package(read) => Self::Refused(read.class().code(), read.code()),
            Error::InvalidProfile => Self::Refused("invalid", "invalid_project_profile"),
            // The setting's name stays in the crate's message; the adapter
            // reports the closed reason.
            Error::UnsupportedSetting(_) => {
                Self::Refused("unsupported_project", "unsupported_project_setting")
            }
            Error::SlicedProject => Self::Refused("unsupported_project", "sliced_project"),
            Error::SignedProject => Self::Refused("unsupported_project", "signed_project"),
            Error::Zip(ZipError::Io(io))
                if io.get_ref().is_some_and(|inner| inner.is::<OutputLimit>()) =>
            {
                Self::Refused("budget", "output_limit")
            }
            Error::Zip(ZipError::Io(io)) => Self::Io(io),
            Error::Zip(_) => Self::Refused("invalid", "invalid_archive"),
        }
    }
}

/// Write the unsliced OrcaSlicer or Bambu Studio project `source` for the
/// other slicer at `destination`, which must not exist yet and never grows
/// past `max_output_bytes`. `direction` is `"orca_to_bambu"` or
/// `"bambu_to_orca"`. A refusal raises `ProjectConversionError(class, code)`
/// and leaves no destination file.
#[pyfunction]
#[pyo3(signature = (source, destination, direction, *, max_memory_bytes, max_output_bytes, timeout_ns))]
fn convert_project(
    py: Python<'_>,
    source: std::path::PathBuf,
    destination: std::path::PathBuf,
    direction: String,
    max_memory_bytes: usize,
    max_output_bytes: u64,
    timeout_ns: u64,
) -> PyResult<String> {
    use std::fs::{File, OpenOptions};
    use std::io::{BufWriter, Read, Write};

    use printstash_3mf::{Control, Limits, ProjectConversion, Reason, contract};

    let converted = detached(py, move || -> Result<String, ProjectFailure> {
        let direction = match direction.as_str() {
            "orca_to_bambu" => ProjectConversion::OrcaToBambu,
            "bambu_to_orca" => ProjectConversion::BambuToOrca,
            other => {
                return Err(ProjectFailure::Misuse(format!(
                    "unknown direction {other:?}"
                )));
            }
        };
        let control = Control::new(
            Limits::default()
                .with_max_memory(max_memory_bytes)
                .with_timeout(std::time::Duration::from_nanos(timeout_ns)),
        );
        let input = File::open(&source)?;
        if input.metadata()?.len() > contract::MAX_ARCHIVE_BYTES {
            let limit = Reason::ArchiveResourceLimit;
            return Err(ProjectFailure::Refused(limit.class().code(), limit.code()));
        }
        let mut bytes = Vec::new();
        (&input)
            .take(contract::MAX_ARCHIVE_BYTES + 1)
            .read_to_end(&mut bytes)?;
        let output = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&destination)?;
        let result = (|| {
            let mut sink = BufWriter::new(CappedOutput {
                inner: &output,
                remaining: max_output_bytes,
            });
            let report = printstash_3mf::convert_project(&bytes, &mut sink, direction, &control)?;
            sink.flush()?;
            drop(sink);
            output.sync_all()?;
            report
                .to_json()
                .map_err(|error| ProjectFailure::Io(error.into()))
        })();
        if result.is_err() {
            // Best effort: the caller's workspace is discarded with the job.
            let _ = std::fs::remove_file(&destination);
        }
        result
    })?;
    match converted {
        Ok(report) => Ok(report),
        Err(ProjectFailure::Refused(class, code)) => {
            Err(ProjectConversionError::new_err((class, code)))
        }
        Err(ProjectFailure::Misuse(message)) => Err(PyValueError::new_err(message)),
        Err(ProjectFailure::Io(error)) => Err(error.into()),
    }
}

mod canonical;
mod cloud;
mod creases;
mod matte;

mod proximity {
    use std::time::{Duration, Instant};

    use pyo3::{
        buffer::PyBuffer,
        exceptions::{PyTimeoutError, PyValueError},
        prelude::*,
        types::PyBytes,
    };

    use super::{bytes_of, detached};
    use crate::proximity::{Error, Index};

    fn deadline(remaining: Option<u64>) -> PyResult<Option<Instant>> {
        if remaining == Some(0) {
            return Err(failure(Error::Deadline));
        }
        remaining
            .map(|ns| {
                Instant::now()
                    .checked_add(Duration::from_nanos(ns))
                    .ok_or_else(|| PyValueError::new_err("invalid_verification_budget"))
            })
            .transpose()
    }

    fn failure(error: Error) -> PyErr {
        match error {
            Error::Deadline => PyTimeoutError::new_err("verification_time_limit"),
            Error::WorkLimit => PyValueError::new_err("proximity_work_limit"),
            Error::InvalidGeometry => PyValueError::new_err("numeric_range"),
        }
    }

    #[pyclass(frozen)]
    pub(super) struct SurfaceIndex(Index);

    #[pymethods]
    impl SurfaceIndex {
        #[new]
        fn new(
            py: Python<'_>,
            triangles: PyBuffer<f64>,
            remaining_ns: Option<u64>,
        ) -> PyResult<Self> {
            let end = deadline(remaining_ns)?;
            if !triangles.is_c_contiguous() || !matches!(triangles.shape(), [1..=2_000_000, 3, 3]) {
                return Err(PyValueError::new_err("invalid_proximity_triangles"));
            }
            // Own a snapshot before releasing the GIL. No Python buffer can
            // mutate the hierarchy between successive ICP iterations.
            let mut mesh = vec![[[0.0; 3]; 3]; triangles.shape()[0]];
            triangles.copy_to_slice(py, mesh.as_flattened_mut().as_flattened_mut())?;
            detached(py, move || Index::build(mesh, end))?
                .map(Self)
                .map_err(failure)
        }

        fn closest<'py>(
            &self,
            py: Python<'py>,
            points: PyBuffer<f64>,
            max_work: usize,
            remaining_ns: Option<u64>,
        ) -> PyResult<[Bound<'py, PyBytes>; 2]> {
            let end = deadline(remaining_ns)?;
            if !points.is_c_contiguous() || !matches!(points.shape(), [1..=5000, 3]) {
                return Err(PyValueError::new_err("invalid_proximity_points"));
            }
            if !(1..=32_000_000).contains(&max_work) {
                return Err(PyValueError::new_err("invalid_proximity_budget"));
            }
            let mut samples = vec![[0.0; 3]; points.shape()[0]];
            points.copy_to_slice(py, samples.as_flattened_mut())?;
            if !samples.iter().flatten().all(|v| v.is_finite()) {
                return Err(PyValueError::new_err("invalid_proximity_points"));
            }
            let (distances, nearest) =
                detached(py, || self.0.closest(&samples, max_work, end))?.map_err(failure)?;
            Ok([
                PyBytes::new(py, bytes_of(&distances)),
                PyBytes::new(py, bytes_of(&nearest)),
            ])
        }
    }
}

/// At most three independent positions per admitted studio triangle.
#[pyfunction]
fn weld_ids<'py>(
    py: Python<'py>,
    vertices: PyBuffer<f32>,
    step: f32,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    if !vertices.is_c_contiguous()
        || !matches!(vertices.shape(), [1..=6_000_000, 3])
        || !step.is_finite()
        || step <= 0.0
    {
        return Err(PyValueError::new_err("invalid_weld_input"));
    }
    let mut points = vec![[0.0; 3]; vertices.shape()[0]];
    vertices.copy_to_slice(py, points.as_flattened_mut())?;
    let ids = detached(py, move || weld::render_ids(points, step))?;
    Ok(ids.map(|values| PyBytes::new(py, bytes_of(&values))))
}

/// One bounded batch of already gathered studio triangles. Never read a
/// Python-owned buffer without the GIL, or trust indices from a mesh here.
#[pyfunction]
fn face_frame<'py>(
    py: Python<'py>,
    triangles: PyBuffer<f32>,
) -> PyResult<[Bound<'py, PyBytes>; 2]> {
    if !triangles.is_c_contiguous() || !matches!(triangles.shape(), [1..=64_000, 3, 3]) {
        return Err(PyValueError::new_err("invalid_face_batch"));
    }
    let mut owned = vec![[[0.0; 3]; 3]; triangles.shape()[0]];
    triangles.copy_to_slice(py, owned.as_flattened_mut().as_flattened_mut())?;
    let (normals, cosines): (Vec<_>, Vec<_>) =
        detached(py, move || owned.into_iter().map(faces::frame).unzip())?;
    Ok([
        PyBytes::new(py, bytes_of(&normals)),
        PyBytes::new(py, bytes_of(&cosines)),
    ])
}

fn indexed_faces(
    py: Python<'_>,
    faces: PyBuffer<i64>,
    vertex_count: usize,
) -> PyResult<Vec<[i64; 3]>> {
    if !matches!(faces.shape(), [1..=crate::MAX_ANALYSIS_FACES, 3])
        || !faces.is_c_contiguous()
        || !(1..=crate::MAX_ANALYSIS_VERTICES).contains(&vertex_count)
    {
        return Err(PyValueError::new_err("invalid_indexed_edges"));
    }
    let mut indices = vec![[0_i64; 3]; faces.shape()[0]];
    faces.copy_to_slice(py, indices.as_flattened_mut())?;
    Ok(indices)
}

/// Gather one batch from the worker's private mesh while holding the GIL.
/// Copy only the referenced rows. Copying all vertices for every batch would
/// turn a linear scan into a full mesh copy per 4096 faces.
#[pyfunction]
fn volume_terms<'py>(
    py: Python<'py>,
    vertices: PyBuffer<f64>,
    faces: PyBuffer<i64>,
    origins: PyBuffer<i64>,
) -> PyResult<Bound<'py, PyBytes>> {
    let invalid = || PyValueError::new_err("invalid_volume_batch");
    if !matches!(vertices.shape(), [1..=crate::MAX_ANALYSIS_VERTICES, 3])
        || !matches!(faces.shape(), [1..=4096, 3])
        || origins.shape() != [faces.shape()[0]]
    {
        return Err(invalid());
    }
    let count = vertices.shape()[0];
    let batch = faces.shape()[0];
    let points = vertices.as_slice_ptr().ok_or_else(invalid)?;
    let indices = faces.as_slice_ptr().ok_or_else(invalid)?;
    let roots = origins.as_slice_ptr().ok_or_else(invalid)?;
    if points.len() != 3 * count || indices.len() != 3 * batch || roots.len() != batch {
        return Err(invalid());
    }
    let point = |index: i64| -> PyResult<[f64; 3]> {
        let i = usize::try_from(index).map_err(|_| invalid())?;
        if i >= count {
            return Err(invalid());
        }
        // SAFETY: PyBuffer pins aligned, typed storage. The C-contiguous
        // buffer has three values per checked row. The worker has no other
        // writers and this loop never detaches or calls back into Python.
        Ok(unsafe { points.cast::<[f64; 3]>().add(i).read() })
    };
    let mut terms = Vec::with_capacity(batch);
    for row in 0..batch {
        // SAFETY: the same pinned layout and ownership apply to these
        // buffers. Both lengths cover this row. Copy values without making
        // Rust references to storage that may alias another input.
        let (face, origin) = unsafe {
            (
                indices.cast::<[i64; 3]>().add(row).read(),
                roots.cast::<i64>().add(row).read(),
            )
        };
        let p = point(origin)?;
        let relative = |index| -> PyResult<[f64; 3]> {
            let v = point(index)?;
            Ok(std::array::from_fn(|j| v[j] - p[j]))
        };
        let a = relative(face[0])?;
        let b = relative(face[1])?;
        let c = relative(face[2])?;
        let cross = (b[1] - a[1]) * (c[2] - b[2]) - (b[2] - a[2]) * (c[1] - b[1]);
        terms.push(cross * (a[0] + b[0] + c[0]));
    }
    Ok(PyBytes::new(py, bytes_of(&terms)))
}

/// Measure indexed topology without retaining a Python buffer across detach.
#[pyfunction]
fn indexed_edges(
    py: Python<'_>,
    faces: PyBuffer<i64>,
    vertex_count: usize,
) -> PyResult<(usize, bool, bool)> {
    let indices = indexed_faces(py, faces, vertex_count)?;
    let edges = detached(py, move || topology::indexed::count(&indices, vertex_count))?
        .map_err(PyValueError::new_err)?;
    Ok((edges.distinct, edges.watertight, edges.winding_consistent))
}

/// Return a component origin per face only for already closed, oriented
/// resources. Neither weld nor repair the original indexed surface.
#[pyfunction]
fn indexed_volume_roots<'py>(
    py: Python<'py>,
    faces: PyBuffer<i64>,
    vertex_count: usize,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let indices = indexed_faces(py, faces, vertex_count)?;
    let result = detached(py, move || {
        let mut roots = vec![0; indices.len()];
        topology::components(&indices, vertex_count, &mut roots)
            .map(|state| (state == topology::Topology::Closed).then_some(roots))
    })?
    .map_err(PyValueError::new_err)?;
    Ok(result.map(|roots| PyBytes::new(py, bytes_of(&roots))))
}

/// The signed volume integral stays in NumPy. Return either an unavailable
/// cause or the original vertex indices and first face per component it needs.
#[pyfunction]
fn facet_topology(
    py: Python<'_>,
    vertices: PyBuffer<f64>,
    faces: PyBuffer<i64>,
) -> PyResult<Py<PyAny>> {
    use pyo3::IntoPyObjectExt;
    use topology::Topology;

    if !faces.is_c_contiguous() || !matches!(faces.shape(), [1..=2_000_000, 3]) {
        return Err(PyValueError::new_err("invalid_facet_faces"));
    }
    let count = faces.shape()[0];
    if !vertices.is_c_contiguous() || vertices.shape() != [count * 3, 3] {
        return Err(PyValueError::new_err("invalid_facet_vertices"));
    }
    // Never access a Python-owned buffer while running without the GIL.
    let mut points = vec![[0.0; 3]; count * 3];
    let mut mapped = vec![[0; 3]; count];
    vertices.copy_to_slice(py, points.as_flattened_mut())?;
    faces.copy_to_slice(py, mapped.as_flattened_mut())?;
    let mut roots = vec![0; count];
    match detached(py, || {
        topology::facet_topology(points, &mut mapped, &mut roots)
    })?
    .map_err(PyValueError::new_err)?
    {
        Topology::NotWatertight => "not_watertight".into_py_any(py),
        Topology::InconsistentWinding => "inconsistent_winding".into_py_any(py),
        Topology::Closed => (
            PyBytes::new(py, bytes_of(&mapped)),
            PyBytes::new(py, bytes_of(&roots)),
        )
            .into_py_any(py),
    }
}

/// The bounded ASCII STL reader (`ascii::Reader`) over a descriptor it owns.
#[pyclass(name = "AsciiStlReader")]
struct AsciiStlReader {
    inner: Option<crate::ascii::Reader>,
}

#[pymethods]
impl AsciiStlReader {
    /// Take ownership of `fd` and read it from its current offset.
    #[new]
    fn new(
        fd: i32,
        max_line: usize,
        max_lines: usize,
        max_bytes: usize,
        max_faces: usize,
        remaining_ns: u64,
    ) -> PyResult<Self> {
        use std::os::fd::FromRawFd;
        if fd < 0 {
            return Err(PyValueError::new_err("invalid descriptor"));
        }
        // SAFETY: the caller transfers an owned, open descriptor.
        let file = unsafe { std::fs::File::from_raw_fd(fd) };
        let reader = crate::ascii::Reader::open(
            file,
            max_line,
            max_lines,
            max_bytes,
            max_faces,
            std::time::Duration::from_nanos(remaining_ns),
        )
        .ok_or_else(|| PyValueError::new_err("unrepresentable deadline"))?;
        Ok(Self {
            inner: Some(reader),
        })
    }

    /// Fill the writable `(n, 3, 3)` float64 buffer with the next facets:
    /// the count written (0 at the end) or the negative failure code.
    fn read_into(&mut self, py: Python<'_>, out: PyBuffer<f64>) -> PyResult<isize> {
        let facets = out.item_count() / 9;
        let address = contiguous(&out, facets * 9, true)?;
        let reader = self
            .inner
            .as_mut()
            .ok_or_else(|| PyValueError::new_err("closed reader"))?;
        let written = detached(py, || {
            // SAFETY: a writable contiguous buffer of `facets` facets, held by `out`.
            let slice = unsafe { std::slice::from_raw_parts_mut(address as *mut [f64; 9], facets) };
            reader.read_into(slice)
        })?;
        drop(out);
        Ok(written)
    }

    /// Release the reader and its descriptor now (also on drop).
    fn close(&mut self) {
        self.inner = None;
    }
}

#[pymodule]
fn printstash_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(floor_grid_candidates, module)?)?;
    module.add("ABI", ABI)?;
    module.add("MESH_WINDOW_ABI", 1)?;
    module.add_function(wrap_pyfunction!(mesh_window, module)?)?;
    module.add("CANONICAL_3MF_ABI", CANONICAL_3MF_ABI)?;
    module.add_function(wrap_pyfunction!(canonical_3mf, module)?)?;
    module.add(
        "Canonical3mfError",
        module.py().get_type::<Canonical3mfError>(),
    )?;
    module.add("PROJECT_CONVERSION_ABI", PROJECT_CONVERSION_ABI)?;
    module.add_function(wrap_pyfunction!(convert_project, module)?)?;
    module.add(
        "ProjectConversionError",
        module.py().get_type::<ProjectConversionError>(),
    )?;
    module.add_class::<AsciiStlReader>()?;
    module.add_function(wrap_pyfunction!(canonical::canonical_geometry, module)?)?;
    module.add("MAX_CREASE_DEGREE", crate::creases::MAX_DEGREE)?;
    module.add_function(wrap_pyfunction!(creases::crease_normals, module)?)?;
    module.add_function(wrap_pyfunction!(matte::matte_depth, module)?)?;
    module.add_function(wrap_pyfunction!(face_frame, module)?)?;
    module.add_function(wrap_pyfunction!(weld_ids, module)?)?;
    module.add_function(wrap_pyfunction!(facet_topology, module)?)?;
    module.add_function(wrap_pyfunction!(indexed_edges, module)?)?;
    module.add_function(wrap_pyfunction!(indexed_volume_roots, module)?)?;
    module.add_function(wrap_pyfunction!(volume_terms, module)?)?;
    module.add_class::<cloud::CloudIndex>()?;
    module.add_class::<proximity::SurfaceIndex>()?;
    module.add_function(wrap_pyfunction!(cover_block_spans, module)?)?;
    module.add_function(wrap_pyfunction!(cover_depth_normals, module)?)?;
    module.add_function(wrap_pyfunction!(cover_depth_shade, module)?)?;
    module.add_function(wrap_pyfunction!(preview_shade, module)?)?;
    #[cfg(feature = "prototypes")]
    {
        module.add_function(wrap_pyfunction!(prototypes::visit_zip_fixture, module)?)?;
        module.add_function(wrap_pyfunction!(prototypes::verify_zip_selection, module)?)?;
    }
    Ok(())
}
