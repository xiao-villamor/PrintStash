use std::path::PathBuf;

use pyo3::{
    buffer::PyBuffer,
    exceptions::{PyOSError, PyValueError},
    prelude::*,
    types::PyBytes,
};

use crate::{cover_normals, cover_spans, floor_grid, zip_fixture, zip_selection};

/// Python adapters refuse a module whose kernel contract differs from theirs.
const ABI: u32 = 2;

#[pyfunction]
#[pyo3(signature = (source, destination=None))]
fn visit_zip_fixture(
    py: Python<'_>,
    source: PathBuf,
    destination: Option<PathBuf>,
) -> PyResult<u64> {
    py.detach(move || zip_fixture::visit_fixture(&source, destination.as_deref()))
        .map_err(|error| PyOSError::new_err(error.to_string()))
}

#[pyfunction]
fn verify_zip_selection(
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
    py.detach(move || {
        zip_selection::verify_selection(&source, &members, limits, || {
            Python::attach(|py| checkpoint.call0(py).map(|_| ()))
        })
    })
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
    let found = py.detach(move || {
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
    });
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

/// Candidate spans of a face block, as `stl_cover_spans` (one row per face row).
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
    let written = py.detach(move || {
        // SAFETY: contiguity and lengths were checked; `spans` is writable.
        unsafe {
            cover_spans::stl_cover_spans(
                tri as *const _,
                bnd as *const [i32; 4],
                faces,
                out as *mut cover_spans::Span,
                rows,
            )
        }
    });
    drop((triangles, bounds, spans));
    Ok(written)
}

/// One bounded depth call of the STL cover callback, followed by the sorted
/// hits and their unit normals (see `cover_normals::ordered_normals`).
///
/// Same buffers and invariants as `stl_cover_depth`; `normals` is the block's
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
    let (pixels, unit) = py.detach(move || {
        let mut winners = vec![[0_u32; 2]; capacity];
        let mut weights = vec![[0.0_f64; 3]; capacity];
        // SAFETY: lengths were checked above; spans come from
        // `stl_cover_spans` for these triangles, as for the ctypes callback.
        let hits = unsafe {
            cover_spans::stl_cover_depth(
                tri as *const _,
                den as *const f32,
                faces,
                spn as *const cover_spans::Span,
                rows,
                width,
                image,
                dep as *mut f64,
                slt as *mut i32,
                winners.as_mut_ptr(),
                weights.as_mut_ptr(),
                capacity,
            )
        };
        let normals = unsafe { std::slice::from_raw_parts(nrm as *const [[f64; 3]; 3], faces) };
        cover_normals::ordered_normals(&winners[..hits], &weights[..hits], normals)
    });
    drop((triangles, denominators, spans, depth, slots, normals));
    Ok((
        PyBytes::new(py, bytes_of(&pixels)),
        PyBytes::new(py, bytes_of(&unit)),
    ))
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
    let rgb: Vec<[u8; 3]> = py.detach(move || {
        let normals = unsafe { std::slice::from_raw_parts(address as *const [f64; 3], count) };
        normals.iter().map(|&n| shader.pixel(n)).collect()
    });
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
    let hits = py.detach(move || {
        let mut winners = vec![[0_u32; 2]; capacity];
        let mut weights = vec![[0.0_f64; 3]; capacity];
        // SAFETY: lengths were checked above; spans come from `stl_cover_spans`.
        let hits = unsafe {
            cover_spans::stl_cover_depth(
                tri as *const _,
                den as *const f32,
                faces,
                spn as *const cover_spans::Span,
                rows,
                width,
                pixels_total,
                dep as *mut f64,
                slt as *mut i32,
                winners.as_mut_ptr(),
                weights.as_mut_ptr(),
                capacity,
            )
        };
        let normals = unsafe { std::slice::from_raw_parts(nrm as *const [[f64; 3]; 3], faces) };
        let image = unsafe { std::slice::from_raw_parts_mut(img as *mut [u8; 3], pixels_total) };
        let (pixels, unit) =
            cover_normals::ordered_normals(&winners[..hits], &weights[..hits], normals);
        for (pixel, n) in pixels.into_iter().zip(unit) {
            image[pixel as usize] = shader.pixel(n);
        }
        hits
    });
    drop((triangles, denominators, spans, depth, slots, normals, image));
    Ok(hits)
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
        let written = py.detach(|| {
            // SAFETY: a writable contiguous buffer of `facets` facets, held by `out`.
            let slice = unsafe { std::slice::from_raw_parts_mut(address as *mut [f64; 9], facets) };
            reader.read_into(slice)
        });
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
    module.add_function(wrap_pyfunction!(visit_zip_fixture, module)?)?;
    module.add_function(wrap_pyfunction!(floor_grid_candidates, module)?)?;
    module.add("ABI", ABI)?;
    module.add_class::<AsciiStlReader>()?;
    module.add_function(wrap_pyfunction!(cover_block_spans, module)?)?;
    module.add_function(wrap_pyfunction!(cover_depth_normals, module)?)?;
    module.add_function(wrap_pyfunction!(cover_depth_shade, module)?)?;
    module.add_function(wrap_pyfunction!(preview_shade, module)?)?;
    module.add_function(wrap_pyfunction!(verify_zip_selection, module)?)?;
    Ok(())
}
