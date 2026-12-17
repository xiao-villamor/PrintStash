//! The viewer mesh producer passes the float32 triangles it read here.

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*, types::PyBytes};

use super::detached;
use crate::viewer_mesh::{self, EncodeError, MAX_TRIANGLES};

/// Encode a C-contiguous `(triangles, 3, 3)` float32 array, with an optional
/// uniform `(r, g, b)` colour, as the browser's compact viewer mesh. Raises
/// `ValueError` with `invalid_shape`, `non_finite` or `no_geometry`.
#[pyfunction]
#[pyo3(signature = (triangles, color=None))]
pub(super) fn encode_viewer_mesh<'py>(
    py: Python<'py>,
    triangles: PyBuffer<f32>,
    color: Option<(u8, u8, u8)>,
) -> PyResult<Bound<'py, PyBytes>> {
    match triangles.shape() {
        &[count, 3, 3] if count <= MAX_TRIANGLES && triangles.is_c_contiguous() => {}
        _ => return Err(PyValueError::new_err("invalid_shape")),
    }
    let start = triangles.buf_ptr() as usize;
    let length = triangles.item_count();
    let color = color.map(|(r, g, b)| [r, g, b]);
    let encoded = detached(py, move || {
        if length == 0 {
            return Err(EncodeError::Shape);
        }
        // SAFETY: the buffer is C-contiguous with the checked shape and an
        // aligned float32 element type (PyBuffer::get); the PyBuffer handle
        // keeps the exporter alive until it drops after this call, and the
        // slice is only read. An empty buffer makes no slice.
        let positions = unsafe { std::slice::from_raw_parts(start as *const f32, length) };
        viewer_mesh::encode(positions, color)
    })?;
    match encoded {
        Ok(bytes) => Ok(PyBytes::new(py, &bytes)),
        Err(EncodeError::Shape) => Err(PyValueError::new_err("invalid_shape")),
        Err(EncodeError::NonFinite) => Err(PyValueError::new_err("non_finite")),
        Err(EncodeError::NoGeometry) => Err(PyValueError::new_err("no_geometry")),
        Err(EncodeError::Codec) => Err(PyValueError::new_err("codec_failed")),
    }
}
