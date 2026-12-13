//! Keep the detached rasterizer independent of borrowed NumPy storage.

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*, types::PyBytes};

use super::{bytes_of, detached};
use crate::matte::{self, MAX_FACES};

type Output<'py> = (usize, Bound<'py, PyBytes>, Bound<'py, PyBytes>);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_matte_depth")
}

#[pyfunction]
pub(super) fn matte_depth<'py>(
    py: Python<'py>,
    view: PyBuffer<f32>,
    screen: PyBuffer<f32>,
    handedness: f32,
    width: usize,
    height: usize,
) -> PyResult<Output<'py>> {
    if !matches!(view.shape(), [1..=MAX_FACES, 3, 3])
        || view.shape() != screen.shape()
        || !view.is_c_contiguous()
        || !screen.is_c_contiguous()
    {
        return Err(invalid());
    }
    let snapshot = |buffer: PyBuffer<f32>| -> PyResult<_> {
        let mut data = vec![[[0.0; 3]; 3]; buffer.shape()[0]];
        buffer.copy_to_slice(py, data.as_flattened_mut().as_flattened_mut())?;
        Ok(data)
    };
    let view = snapshot(view)?;
    let screen = snapshot(screen)?;
    let hits = detached(py, move || {
        matte::depth(&view, &screen, handedness, width, height)
    })?
    .map_err(|_| invalid())?;
    Ok((
        hits.front_count,
        PyBytes::new(py, bytes_of(&hits.indices)),
        PyBytes::new(py, bytes_of(&hits.samples)),
    ))
}
