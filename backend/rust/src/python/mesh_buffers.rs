//! The 3MF scene reader fills lib3mf's float32 positions and uint32 indices,
//! then passes them here with its own float64 and int64 outputs.

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*};

use super::detached;
use crate::{MAX_ANALYSIS_FACES, MAX_ANALYSIS_VERTICES, mesh_buffers};

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_mesh_buffers")
}

/// The address range of a C-contiguous `(rows, 3)` buffer of at most `limit`
/// rows, writable when `output` is set.
fn rows<T: pyo3::buffer::Element>(
    buffer: &PyBuffer<T>,
    limit: usize,
    output: bool,
) -> PyResult<(usize, usize)> {
    match buffer.shape() {
        &[rows, 3] if rows <= limit && buffer.is_c_contiguous() => {}
        _ => return Err(invalid()),
    }
    if output && buffer.readonly() {
        return Err(invalid());
    }
    let start = buffer.buf_ptr() as usize;
    Ok((start, start + buffer.len_bytes()))
}

fn overlaps(left: (usize, usize), right: (usize, usize)) -> bool {
    left.0 < right.1 && right.0 < left.1
}

/// Widen and scale one mesh into the caller's outputs. Returns false when a
/// scaled coordinate is not finite or lies beyond `reach`; the outputs are
/// then partly written and must be discarded. Indices are written only for
/// accepted positions.
#[pyfunction]
pub(super) fn widen_mesh(
    py: Python<'_>,
    vertices: PyBuffer<f32>,
    faces: PyBuffer<u32>,
    unit: f64,
    reach: f64,
    positions: PyBuffer<f64>,
    indices: PyBuffer<i64>,
) -> PyResult<bool> {
    if !(unit.is_finite() && unit > 0.0 && reach.is_finite() && reach >= 0.0)
        || positions.shape() != vertices.shape()
        || indices.shape() != faces.shape()
    {
        return Err(invalid());
    }
    let source = rows(&vertices, MAX_ANALYSIS_VERTICES, false)?;
    let corners = rows(&faces, MAX_ANALYSIS_FACES, false)?;
    let target = rows(&positions, MAX_ANALYSIS_VERTICES, true)?;
    let widened = rows(&indices, MAX_ANALYSIS_FACES, true)?;
    for output in [target, widened] {
        if [source, corners]
            .into_iter()
            .any(|input| overlaps(input, output))
        {
            return Err(invalid());
        }
    }
    if overlaps(target, widened) {
        return Err(invalid());
    }
    let coordinates = vertices.item_count();
    let entries = faces.item_count();
    detached(py, move || {
        // SAFETY: each buffer is C-contiguous with the checked shape and an
        // aligned element type (PyBuffer::get), the outputs are writable and
        // no output overlaps another buffer. The PyBuffer handles keep every
        // exporter alive until they drop after this call. Empty buffers make
        // no slice, since their pointer need not be valid.
        let accepted = coordinates == 0
            || mesh_buffers::scale_positions(
                unsafe { std::slice::from_raw_parts(source.0 as *const f32, coordinates) },
                unit,
                reach,
                unsafe { std::slice::from_raw_parts_mut(target.0 as *mut f64, coordinates) },
            );
        if accepted && entries != 0 {
            mesh_buffers::widen_indices(
                unsafe { std::slice::from_raw_parts(corners.0 as *const u32, entries) },
                unsafe { std::slice::from_raw_parts_mut(widened.0 as *mut i64, entries) },
            );
        }
        accepted
    })
}
