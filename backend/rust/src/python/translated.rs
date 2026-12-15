//! Bulk adapter for admitted 3MF resources and their original build order.
use super::{
    indexed_faces,
    volume::{indexed_integral, positions},
};
use crate::{
    MAX_ANALYSIS_FACES, MAX_ANALYSIS_VERTICES,
    topology::{
        measurement::FacetVolume,
        translated::{self, Resource},
    },
};
use pyo3::{
    IntoPyObjectExt, buffer::PyBuffer, exceptions::PyValueError, prelude::*, types::PyList,
};

const MAX_INSTANCES: usize = 2048;

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_translated_scene")
}

#[pyfunction]
pub(super) fn translated_scene(
    py: Python<'_>,
    sources: &Bound<'_, PyList>,
    build: &Bound<'_, PyList>,
) -> PyResult<Py<PyAny>> {
    if !(1..=MAX_INSTANCES).contains(&build.len()) || !(1..=build.len()).contains(&sources.len()) {
        return Err(invalid());
    }
    let meshes: Vec<(PyBuffer<f64>, PyBuffer<i64>)> = sources.extract()?;
    let mut placements = Vec::with_capacity(build.len());
    let mut seen = vec![false; meshes.len()];
    let (mut vertex_count, mut face_count) = (0, 0);
    for entry in build.iter() {
        let (id, matrix): (usize, PyBuffer<f64>) = entry.extract()?;
        let (points, faces) = meshes.get(id).ok_or_else(invalid)?;
        if matrix.shape() != [4, 4]
            || !matrix.is_c_contiguous()
            || !matches!(points.shape(), [1..=MAX_ANALYSIS_VERTICES, 3])
            || !matches!(faces.shape(), [1..=MAX_ANALYSIS_FACES, 3])
        {
            return Err(invalid());
        }
        seen[id] = true;
        vertex_count += points.shape()[0];
        face_count += faces.shape()[0];
        if vertex_count > MAX_ANALYSIS_VERTICES || face_count > MAX_ANALYSIS_FACES {
            return Err(invalid());
        }
        let mut transform = [[0.0; 4]; 4];
        matrix.copy_to_slice(py, transform.as_flattened_mut())?;
        // Decide eligibility for the complete build before touching any
        // source topology. A nearly-identity transform is still affine.
        let Some(delta) = translated::translation(transform) else {
            return Ok(py.None());
        };
        placements.push((id, delta));
    }
    if seen.contains(&false) {
        return Err(invalid());
    }

    let mut resources = Vec::with_capacity(meshes.len());
    for (vertices, faces) in meshes {
        let point = positions(&vertices)?;
        let count = vertices.shape()[0];
        let indices = indexed_faces(py, faces, count)?;
        let volume = indexed_integral(py, &indices, count, &point)?;
        if matches!(volume, FacetVolume::Signed(v) if v == 0.0 || !v.is_finite()) {
            // The general owner rescales each such resource by powers of
            // two before interpreting a zero or overflowing integral.
            return Ok(py.None());
        }
        resources.push(Resource::from_indexed(count, &indices, point, volume));
    }
    let Some((low, high, volume)) = translated::place(&resources, &placements) else {
        return Ok(py.None());
    };
    match volume {
        FacetVolume::NotWatertight => (low, high, face_count, "not_watertight").into_py_any(py),
        FacetVolume::InconsistentWinding => {
            (low, high, face_count, "inconsistent_winding").into_py_any(py)
        }
        FacetVolume::Signed(value) => (low, high, face_count, value).into_py_any(py),
    }
}
