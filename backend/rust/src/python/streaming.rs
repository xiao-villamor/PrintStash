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
            self.camera.rotate(triangles.as_flattened_mut());
            self.frame.draw(&triangles, middle, scale, remaining)
        })
    }

    fn write(&self, py: Python<'_>, target: PyBuffer<f32>) -> PyResult<()> {
        if target.shape() != self.frame.shape() || !target.is_c_contiguous() || target.readonly() {
            return Err(invalid());
        }
        target.copy_from_slice(py, &self.frame.pixels())
    }
}
