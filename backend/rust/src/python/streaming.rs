//! A streamed STL only transfers rotated chunks and the final depth frame.

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*};

use crate::streaming_depth::{Frame, MAX_FACES};

use super::detached;

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_streaming_depth")
}

#[pyclass]
pub(super) struct StreamingDepth(Frame);

#[pymethods]
impl StreamingDepth {
    #[new]
    fn new(width: usize, height: usize, batch: usize) -> PyResult<Self> {
        Frame::new(width, height, batch)
            .map(Self)
            .ok_or_else(invalid)
    }

    fn draw(
        &mut self,
        py: Python<'_>,
        view: PyBuffer<f64>,
        middle: [f64; 2],
        scale: f64,
        remaining: usize,
    ) -> PyResult<Option<(usize, bool)>> {
        if !matches!(view.shape(), [1..=MAX_FACES, 3, 3]) || !view.is_c_contiguous() {
            return Err(invalid());
        }
        let mut triangles = vec![[[0.0; 3]; 3]; view.shape()[0]];
        view.copy_to_slice(py, triangles.as_flattened_mut().as_flattened_mut())?;
        detached(py, || self.0.draw(&triangles, middle, scale, remaining))
    }

    fn write(&self, py: Python<'_>, target: PyBuffer<f32>) -> PyResult<()> {
        if target.shape() != self.0.shape() || !target.is_c_contiguous() || target.readonly() {
            return Err(invalid());
        }
        target.copy_from_slice(py, &self.0.pixels())
    }
}
