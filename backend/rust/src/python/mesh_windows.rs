//! A 3MF part keeps its unfinished tag in the reader, even when Python
//! receives just a triangle count. The archive owner checks cancellation
//! between windows and compressed blocks.
use super::detached;
use crate::mesh_window::{self, Split};
use pyo3::{IntoPyObjectExt, exceptions::PyValueError, prelude::*, types::PyBytes};

use crate::deflated_mesh::{Inflater, InvalidPart, MAX_CHUNK};
const MAX_CARRY: usize = 64 * 1024;

#[pyclass]
pub(super) struct MeshWindows {
    carry: Vec<u8>,
    markup_only: bool,
}

#[pymethods]
impl MeshWindows {
    #[new]
    #[pyo3(signature = (*, markup_only=false))]
    fn new(markup_only: bool) -> Self {
        Self {
            carry: Vec::new(),
            markup_only,
        }
    }

    fn push(&mut self, py: Python<'_>, chunk: &Bound<'_, PyBytes>) -> PyResult<(Py<PyAny>, usize)> {
        self.advance(py, chunk.as_bytes())
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        if self.carry.len() > MAX_CARRY {
            return Err(PyValueError::new_err("invalid_mesh_window"));
        }
        if self.markup_only {
            return self.markup(py, &[]);
        }
        let tail = std::mem::take(&mut self.carry);
        match mesh_window::triangle_count(&tail) {
            Some(count) => count.into_py_any(py),
            None => Ok(PyBytes::new(py, &tail).into_any().unbind()),
        }
    }
}

impl MeshWindows {
    fn advance(&mut self, py: Python<'_>, bytes: &[u8]) -> PyResult<Window> {
        if !(1..=MAX_CHUNK).contains(&bytes.len()) || self.carry.len() > MAX_CARRY {
            return Err(PyValueError::new_err("invalid_mesh_window"));
        }
        if self.markup_only {
            let Some(end) = mesh_window::window_end(&self.carry, bytes) else {
                self.carry.extend_from_slice(bytes);
                return Ok((PyBytes::new(py, b"").into_any().unbind(), self.carry.len()));
            };
            let item = self.markup(py, &bytes[..end])?;
            self.carry.extend_from_slice(&bytes[end..]);
            return Ok((item, self.carry.len()));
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

    fn markup(&mut self, py: Python<'_>, body: &[u8]) -> PyResult<Py<PyAny>> {
        let kept = detached(py, || {
            self.carry.extend_from_slice(body);
            mesh_window::retain_markup(&mut self.carry)
        })?;
        let item = PyBytes::new(py, &self.carry[..kept]);
        self.carry.clear();
        Ok(item.into_any().unbind())
    }
}

/// A compressed block can finish many windows, or only part of one. Return
/// its new offset so callers can lend the remaining bytes without slicing.
#[pyclass]
pub(super) struct DeflatedMeshWindows {
    inflater: Inflater,
    windows: MeshWindows,
}

type Window = (Py<PyAny>, usize);

fn invalid_part(_: InvalidPart) -> PyErr {
    PyValueError::new_err("invalid_deflated_mesh")
}

#[pymethods]
impl DeflatedMeshWindows {
    #[new]
    fn new(packed: usize, raw: usize, crc: u32, size: usize, markup_only: bool) -> PyResult<Self> {
        Ok(Self {
            inflater: Inflater::new(packed, raw, crc, size).map_err(invalid_part)?,
            windows: MeshWindows::new(markup_only),
        })
    }

    fn push(
        &mut self,
        py: Python<'_>,
        block: &Bound<'_, PyBytes>,
        offset: usize,
    ) -> PyResult<(usize, Option<Window>)> {
        let input = block
            .as_bytes()
            .get(offset..)
            .ok_or_else(|| invalid_part(InvalidPart))?;
        let (used, chunk) = detached(py, || self.inflater.feed(input))?.map_err(invalid_part)?;
        let result = chunk
            .map(|bytes| self.windows.advance(py, bytes))
            .transpose()?;
        Ok((offset + used, result))
    }

    fn finish(&mut self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        if !self.inflater.finished() {
            return Err(invalid_part(InvalidPart));
        }
        self.windows.finish(py)
    }
}
