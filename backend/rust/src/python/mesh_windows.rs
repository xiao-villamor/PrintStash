//! A 3MF part keeps its unfinished tag in the reader, even when Python
//! receives just a triangle count. ZIP validation and cancellation remain
//! with the archive owner at the original physical read boundaries.
use super::detached;
use crate::mesh_window::{self, Split};
use pyo3::{IntoPyObjectExt, exceptions::PyValueError, prelude::*, types::PyBytes};

const MAX_CHUNK: usize = 1024 * 1024;
const MAX_CARRY: usize = 64 * 1024;

#[pyclass]
pub(super) struct MeshWindows {
    carry: Vec<u8>,
}

#[pymethods]
impl MeshWindows {
    #[new]
    fn new() -> Self {
        Self { carry: Vec::new() }
    }

    fn push(&mut self, py: Python<'_>, chunk: &Bound<'_, PyBytes>) -> PyResult<(Py<PyAny>, usize)> {
        let bytes = chunk.as_bytes();
        if !(1..=MAX_CHUNK).contains(&bytes.len()) || self.carry.len() > MAX_CARRY {
            return Err(PyValueError::new_err("invalid_mesh_window"));
        }
        let split = detached(py, || mesh_window::split(&self.carry, bytes))?;
        let Split::Window { end, triangles } = split else {
            // The whole physical read belongs to the pending tag. Preserve
            // the empty window so a first-window probe cannot skip ahead.
            self.carry.extend_from_slice(bytes);
            return Ok((0usize.into_py_any(py)?, self.carry.len()));
        };
        let item = match triangles {
            Some(count) => count.into_py_any(py)?,
            None => {
                let prefix = self.carry.len();
                PyBytes::new_with(py, prefix + end, |out| {
                    out[..prefix].copy_from_slice(&self.carry);
                    out[prefix..].copy_from_slice(&bytes[..end]);
                    Ok(())
                })?
                .into_any()
                .unbind()
            }
        };
        self.carry.clear();
        self.carry.extend_from_slice(&bytes[end..]);
        // The archive reader checks this length *after* yielding the
        // physical window. A partial probe may intentionally stop there.
        Ok((item, self.carry.len()))
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        if self.carry.len() > MAX_CARRY {
            return Err(PyValueError::new_err("invalid_mesh_window"));
        }
        let tail = std::mem::take(&mut self.carry);
        match mesh_window::triangle_count(&tail) {
            Some(count) => count.into_py_any(py),
            None => Ok(PyBytes::new(py, &tail).into_any().unbind()),
        }
    }
}
