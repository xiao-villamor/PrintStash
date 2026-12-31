//! The adapter returns writable corner normals for the portable fan pass.

use pyo3::{
    buffer::PyBuffer,
    exceptions::PyValueError,
    prelude::*,
    types::{PyByteArray, PyBytes},
};

use super::{bytes_of, detached};
use crate::creases::{self, MAX_FACES};

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_crease_normals")
}

#[pyfunction]
pub(super) fn crease_normals<'py>(
    py: Python<'py>,
    normals: PyBuffer<f32>,
    angles: PyBuffer<f32>,
    positions: PyBuffer<i32>,
    position_count: usize,
    crease: f32,
    coplanar: f32,
) -> PyResult<(Bound<'py, PyByteArray>, Bound<'py, PyBytes>)> {
    if !matches!(normals.shape(), [1..=MAX_FACES, 3])
        || angles.shape() != [normals.item_count()]
        || positions.shape() != angles.shape()
        || !normals.is_c_contiguous()
        || !angles.is_c_contiguous()
        || !positions.is_c_contiguous()
    {
        return Err(invalid());
    }
    let mut faces = vec![[0.0; 3]; normals.shape()[0]];
    normals.copy_to_slice(py, faces.as_flattened_mut())?;
    let weights = angles.to_vec(py)?;
    let ids = positions.to_vec(py)?;
    let result = detached(py, move || {
        creases::calculate(&faces, &weights, ids, position_count, crease, coplanar)
    })?
    .map_err(|_| invalid())?;
    Ok((
        PyByteArray::new(py, bytes_of(&result.normals)),
        PyBytes::new(py, bytes_of(&result.pending)),
    ))
}
