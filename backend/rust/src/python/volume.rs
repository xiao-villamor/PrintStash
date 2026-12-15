//! Volume adapters. A detached topology pass owns every byte it reads.
//! For indexed resources the source can contain millions of unused positions.
//! Gather only the referenced rows with the GIL after proving connectivity.

use super::{detached, indexed_faces};
use crate::{
    MAX_ANALYSIS_FACES, MAX_ANALYSIS_VERTICES,
    topology::{
        self, Topology,
        measurement::{FacetVolume, Source},
    },
    volume,
};
use pyo3::{IntoPyObjectExt, buffer::PyBuffer, exceptions::PyValueError, prelude::*};

#[pyfunction]
pub(super) fn measure_arrays(
    py: Python<'_>,
    vertices: PyBuffer<f64>,
    faces: PyBuffer<i64>,
) -> PyResult<Py<PyAny>> {
    if !faces.is_c_contiguous() || !matches!(faces.shape(), [1..=MAX_ANALYSIS_FACES, 3]) {
        return Err(PyValueError::new_err("invalid_facet_faces"));
    }
    let point =
        positions(&vertices).map_err(|_| PyValueError::new_err("invalid_facet_vertices"))?;
    let count = vertices.shape()[0];
    let indices = indexed_faces(py, faces, count)?;
    // The pinned source is read while attached. Once compacted, both
    // topology passes and the reduction own their entire working set.
    let source = Source::gather(count, indices, point).map_err(PyValueError::new_err)?;
    let result = detached(py, move || source.measure())?.map_err(PyValueError::new_err)?;
    match result {
        None => Ok(py.None()),
        Some((size, FacetVolume::NotWatertight)) => (size, "not_watertight").into_py_any(py),
        Some((size, FacetVolume::InconsistentWinding)) => {
            (size, "inconsistent_winding").into_py_any(py)
        }
        Some((size, FacetVolume::Signed(value))) => (size, value).into_py_any(py),
    }
}

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_volume_input")
}

pub(super) fn positions(vertices: &PyBuffer<f64>) -> PyResult<impl Fn(usize) -> [f64; 3] + '_> {
    if !matches!(vertices.shape(), [1..=MAX_ANALYSIS_VERTICES, 3]) {
        return Err(invalid());
    }
    let points = vertices.as_slice_ptr().ok_or_else(invalid)?;
    let count = vertices.shape()[0];
    if points.len() != 3 * count {
        return Err(invalid());
    }
    Ok(move |index| {
        assert!(index < count);
        // SAFETY: PyBuffer pins a typed, aligned, contiguous buffer of count
        // triples. The private mesh has no other writers. The gather holds
        // the GIL, makes no Python calls and never aliases a Rust reference.
        unsafe { points.cast::<[f64; 3]>().add(index).read() }
    })
}

/// Keep topology and origins private. An open or misoriented resource still
/// needs the caller's existing whole-scene rules, without a local repair.
#[pyfunction]
pub(super) fn indexed_volume(
    py: Python<'_>,
    vertices: PyBuffer<f64>,
    faces: PyBuffer<i64>,
) -> PyResult<Py<PyAny>> {
    let count = match vertices.shape() {
        &[count @ 1..=MAX_ANALYSIS_VERTICES, 3] if vertices.is_c_contiguous() => count,
        _ => return Err(invalid()),
    };
    let indices = indexed_faces(py, faces, count)?;
    let point = positions(&vertices)?;
    match indexed_integral(py, &indices, count, point)? {
        FacetVolume::NotWatertight => "not_watertight".into_py_any(py),
        FacetVolume::InconsistentWinding => "inconsistent_winding".into_py_any(py),
        FacetVolume::Signed(value) => value.into_py_any(py),
    }
}

pub(super) fn indexed_integral(
    py: Python<'_>,
    indices: &[[i64; 3]],
    count: usize,
    point: impl Fn(usize) -> [f64; 3],
) -> PyResult<FacetVolume> {
    let mut roots = vec![0; indices.len()];
    let state = detached(py, || topology::components(indices, count, &mut roots))?
        .map_err(PyValueError::new_err)?;
    Ok(match state {
        Topology::NotWatertight => FacetVolume::NotWatertight,
        Topology::InconsistentWinding => FacetVolume::InconsistentWinding,
        Topology::Closed => FacetVolume::Signed(volume::from_roots(indices, &roots, point)),
    })
}
