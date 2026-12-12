//! Owned, bounded snapshots for one canonical hash invocation.

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*, types::PyBytes};

use super::{bytes_of, detached};
use crate::canonical::{self, MAX_FACES, MAX_VERTICES};

type Hashes<'py> = [Bound<'py, PyBytes>; 4];
type Output<'py> = (Hashes<'py>, Hashes<'py>, [i8; 3], Bound<'py, PyBytes>, u64);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_canonical_geometry")
}

#[pyfunction]
pub(super) fn canonical_geometry<'py>(
    py: Python<'py>,
    vertices: PyBuffer<f64>,
    faces: PyBuffer<i64>,
    step: f64,
    version: &[u8],
    scale: &[u8],
) -> PyResult<Output<'py>> {
    if !matches!(vertices.shape(), [1..=MAX_VERTICES, 3])
        || !matches!(faces.shape(), [1..=MAX_FACES, 3])
        || !vertices.is_c_contiguous()
        || !faces.is_c_contiguous()
        || !(1..=64).contains(&version.len())
        || !(1..=32).contains(&scale.len())
    {
        return Err(invalid());
    }
    let mut indices = vec![[0_i64; 3]; faces.shape()[0]];
    faces.copy_to_slice(py, indices.as_flattened_mut())?;
    let mut points = vec![[0.0; 3]; vertices.shape()[0]];
    vertices.copy_to_slice(py, points.as_flattened_mut())?;
    let result = detached(py, move || {
        canonical::calculate(points, indices, step, version, scale)
    })?
    .map_err(|_| invalid())?;
    Ok((
        result.physical.map(|d| PyBytes::new(py, &d)),
        result.normalized.map(|d| PyBytes::new(py, &d)),
        result.signs,
        PyBytes::new(py, bytes_of(&result.faces)),
        result.seed,
    ))
}
