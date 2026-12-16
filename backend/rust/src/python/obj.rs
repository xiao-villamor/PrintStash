//! Preview arrays from a common OBJ source (`obj_preview`).

use std::fs::File;
use std::io::Read;
use std::os::fd::BorrowedFd;
use std::os::unix::fs::FileExt;
use std::time::{Duration, Instant};

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*};

use crate::obj_preview::{self, Failure, Limits, MAX_LINE_LIMIT, Preview};

use super::{contiguous, detached};

/// The contract `app/modules/media/native_obj.py` implements.
pub(super) const OBJ_PREVIEW_ABI: u32 = 1;

/// Negative results of `read_obj_preview`.
fn code(failure: Failure) -> i32 {
    match failure {
        Failure::Io => -1,
        Failure::ResourceLimit => -2,
        Failure::InvalidSource => -3,
        Failure::Declined => -4,
    }
}

/// Positioned reads of a private duplicate, from offset zero. The caller's
/// descriptor offset is shared with a duplicate, so it is never moved.
struct Positioned {
    file: File,
    offset: u64,
}

impl Read for Positioned {
    fn read(&mut self, buffer: &mut [u8]) -> std::io::Result<usize> {
        let read = self.file.read_at(buffer, self.offset)?;
        self.offset += read as u64;
        Ok(read)
    }
}

/// Accepted source arrays, each moved once into an exactly sized buffer.
#[pyclass(name = "ObjPreview")]
pub(super) struct ObjPreview(Preview);

#[pymethods]
impl ObjPreview {
    #[getter]
    fn vertex_count(&self) -> usize {
        self.0.vertex_count()
    }

    #[getter]
    fn triangle_count(&self) -> usize {
        self.0.triangle_count()
    }

    /// Move the positions into a writable contiguous `(vertex_count, 3)` float64 buffer.
    fn take_positions(&mut self, py: Python<'_>, out: PyBuffer<f64>) -> PyResult<()> {
        let items = 3 * self.0.vertex_count();
        let address = contiguous(&out, items, true)?;
        let preview = &mut self.0;
        detached(py, || {
            // SAFETY: a writable contiguous buffer of `items` float64, held by `out`.
            let slice = unsafe { std::slice::from_raw_parts_mut(address as *mut f64, items) };
            preview.take_positions(slice)
        })?
        .map_err(|_| PyValueError::new_err("positions were already taken"))
    }

    /// Move the indices into a writable contiguous `(triangle_count, 3)` int64 buffer.
    fn take_indices(&mut self, py: Python<'_>, out: PyBuffer<i64>) -> PyResult<()> {
        let items = 3 * self.0.triangle_count();
        let address = contiguous(&out, items, true)?;
        let preview = &mut self.0;
        detached(py, || {
            // SAFETY: a writable contiguous buffer of `items` int64, held by `out`.
            let slice = unsafe { std::slice::from_raw_parts_mut(address as *mut i64, items) };
            preview.take_indices(slice)
        })?
        .map_err(|_| PyValueError::new_err("indices were already taken"))
    }
}

/// Read the whole source behind `fd` (which stays the caller's) without the
/// GIL. Returns an `ObjPreview`, or a negative code: -1 read error, -2
/// resource limit, -3 invalid source, -4 declined to the Python reader.
#[pyfunction]
pub(super) fn read_obj_preview(
    py: Python<'_>,
    fd: i32,
    max_line_bytes: usize,
    max_lines: usize,
    max_source_bytes: usize,
    max_triangles: usize,
    remaining_ns: u64,
) -> PyResult<Py<PyAny>> {
    if fd < 0 || max_line_bytes > MAX_LINE_LIMIT {
        return Err(PyValueError::new_err("invalid OBJ preview request"));
    }
    let deadline = Instant::now()
        .checked_add(Duration::from_nanos(remaining_ns))
        .ok_or_else(|| PyValueError::new_err("unrepresentable deadline"))?;
    let limits = Limits {
        max_line_bytes,
        max_lines,
        max_source_bytes,
        max_triangles,
        deadline,
    };
    let result = detached(py, move || {
        // SAFETY: the caller keeps `fd` open for this call; only a duplicate
        // owned here is read.
        let file = unsafe { BorrowedFd::borrow_raw(fd) }
            .try_clone_to_owned()
            .map_err(|_| Failure::Io)?;
        obj_preview::read(
            &mut Positioned {
                file: file.into(),
                offset: 0,
            },
            limits,
        )
    })?;
    match result {
        Ok(preview) => Ok(Py::new(py, ObjPreview(preview))?.into_any()),
        Err(failure) => Ok(code(failure).into_pyobject(py)?.into_any().unbind()),
    }
}
