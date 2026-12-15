//! A streamed STL only transfers source chunks and the final depth frame.

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*, types::PyBytes};

use crate::rotation::Rotation;
use crate::streaming_depth::{Frame, MAX_FACES};

use super::detached;

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_streaming_depth")
}

/// Small camera frames, host qualification and sampled STL chunks.
#[pyfunction]
pub(super) fn rotate_points<'py>(
    py: Python<'py>,
    points: PyBuffer<f64>,
    center: [f64; 3],
    rows: [[f64; 3]; 3],
) -> PyResult<Bound<'py, PyBytes>> {
    if !matches!(points.shape(), [1..=192_000, 3]) || !points.is_c_contiguous() {
        return Err(PyValueError::new_err("invalid_rotation_points"));
    }
    let mut owned = vec![[0.0; 3]; points.shape()[0]];
    points.copy_to_slice(py, owned.as_flattened_mut())?;
    detached(py, || Rotation { center, rows }.rotate(&mut owned))?;
    Ok(PyBytes::new(py, bytemuck::cast_slice(&owned)))
}

#[pyclass]
pub(super) struct StreamingDepth {
    frame: Frame,
    camera: Rotation,
}

#[pyclass]
pub(super) struct BinaryStlScan(crate::binary_stl::Scan);

fn scan_error(error: crate::binary_stl::Refusal) -> PyErr {
    use crate::binary_stl::Refusal;
    PyValueError::new_err(match error {
        Refusal::Block => "invalid_binary_stl_block",
        Refusal::Coordinate => "non-finite coordinate",
    })
}

/// The reader supplies a private slice of its final facet array. Never
/// expose a partial array to a caller if a later record or the EOF check fails.
#[pyfunction]
pub(super) fn decode_binary_into(
    block: &Bound<'_, PyBytes>,
    target: PyBuffer<f64>,
) -> PyResult<()> {
    use crate::binary_stl::{self, Triangle};
    let records = binary_stl::records(block.as_bytes()).map_err(scan_error)?;
    let invalid_target = || PyValueError::new_err("invalid_binary_stl_target");
    if target.readonly() || target.shape() != [records.len(), 3, 3] {
        return Err(invalid_target());
    }
    let out = target.as_slice_ptr().ok_or_else(invalid_target)?;
    if out.len() != 9 * records.len() {
        return Err(invalid_target());
    }
    for (i, record) in records.iter().enumerate() {
        let triangle = binary_stl::decode(record).map_err(scan_error)?;
        // SAFETY: PyBuffer pins a writable, aligned C-order target of exactly
        // records.len() triangles, isolated from the immutable bytes. The
        // GIL stays held. Write without reading uninitialized storage.
        unsafe { out.cast::<Triangle>().add(i).write(triangle) };
    }
    Ok(())
}

#[pymethods]
impl BinaryStlScan {
    #[new]
    fn new() -> Self {
        Self(crate::binary_stl::Scan::default())
    }

    fn update(&mut self, py: Python<'_>, block: &Bound<'_, PyBytes>) -> PyResult<()> {
        let data = block.as_bytes();
        detached(py, || self.0.push(data).map(|_| ()))?.map_err(scan_error)
    }

    fn evidence(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        use pyo3::IntoPyObjectExt;
        let result = self
            .0
            .evidence()
            .ok_or_else(|| PyValueError::new_err("empty_binary_stl_scan"))?;
        (
            result.count,
            PyBytes::new(py, &result.digest),
            result.lower,
            result.upper,
        )
            .into_py_any(py)
    }
}

impl StreamingDepth {
    fn project(
        &mut self,
        triangles: &mut [crate::binary_stl::Triangle],
        middle: [f64; 2],
        scale: f64,
        remaining: usize,
    ) -> Option<(usize, bool)> {
        self.camera.rotate(triangles.as_flattened_mut());
        self.frame.draw(triangles, middle, scale, remaining)
    }
}

#[pymethods]
impl StreamingDepth {
    #[new]
    fn new(
        width: usize,
        height: usize,
        batch: usize,
        center: [f64; 3],
        rows: [[f64; 3]; 3],
    ) -> PyResult<Self> {
        Ok(Self {
            frame: Frame::new(width, height, batch).ok_or_else(invalid)?,
            camera: Rotation { center, rows },
        })
    }

    fn draw(
        &mut self,
        py: Python<'_>,
        source: PyBuffer<f64>,
        middle: [f64; 2],
        scale: f64,
        remaining: usize,
    ) -> PyResult<Option<(usize, bool)>> {
        if !matches!(source.shape(), [1..=MAX_FACES, 3, 3]) || !source.is_c_contiguous() {
            return Err(invalid());
        }
        let mut triangles = vec![[[0.0; 3]; 3]; source.shape()[0]];
        source.copy_to_slice(py, triangles.as_flattened_mut().as_flattened_mut())?;
        detached(py, || {
            self.project(&mut triangles, middle, scale, remaining)
        })
    }

    /// Keep the source hash, XYZ extrema and depth candidates on the same
    /// decoded block. The reader has already bounded the input read.
    fn draw_binary(
        &mut self,
        py: Python<'_>,
        scan: &mut BinaryStlScan,
        block: &Bound<'_, PyBytes>,
        middle: [f64; 2],
        scale: f64,
        remaining: usize,
    ) -> PyResult<Option<(usize, bool)>> {
        let data = block.as_bytes();
        detached(py, || {
            let triangles = scan.0.push(data)?;
            Ok(self.project(triangles, middle, scale, remaining))
        })?
        .map_err(scan_error)
    }

    fn write(&self, py: Python<'_>, target: PyBuffer<f32>) -> PyResult<()> {
        if target.shape() != self.frame.shape() || !target.is_c_contiguous() || target.readonly() {
            return Err(invalid());
        }
        target.copy_from_slice(py, &self.frame.pixels())
    }
}
