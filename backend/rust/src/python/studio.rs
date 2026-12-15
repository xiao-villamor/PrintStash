//! All inputs are bounded copies before releasing the GIL. Only the final
//! RGBA frame needs to leave the camera.

use pyo3::{
    buffer::PyBuffer,
    exceptions::PyValueError,
    prelude::*,
    types::{PyByteArray, PyBytes},
};

use super::{ShaderParams, detached, shader};
use crate::{MAX_ANALYSIS_VERTICES, cover::MAX_FACES, rotation, studio::Studio};

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_studio_view")
}

fn positions(py: Python<'_>, points: PyBuffer<f32>, limit: usize) -> PyResult<Vec<[f32; 3]>> {
    if !matches!(points.shape(), [3..=MAX_ANALYSIS_VERTICES, 3])
        || points.shape()[0] > limit
        || !points.is_c_contiguous()
    {
        return Err(invalid());
    }
    let mut owned = vec![[0.0; 3]; points.shape()[0]];
    points.copy_to_slice(py, owned.as_flattened_mut())?;
    Ok(owned)
}

/// Verify the installed float32 matrix product before selecting StudioView.
#[pyfunction]
pub(super) fn rotate_vertices<'py>(
    py: Python<'py>,
    points: PyBuffer<f32>,
    rows: [[f32; 3]; 3],
) -> PyResult<Bound<'py, PyBytes>> {
    let mut owned = positions(py, points, MAX_FACES)?;
    detached(py, || rotation::rotate_vertices(&mut owned, rows))?;
    Ok(PyBytes::new(py, bytemuck::cast_slice(&owned)))
}

#[pyclass]
pub(super) struct StudioView(Studio);

#[pymethods]
impl StudioView {
    #[new]
    fn new(
        py: Python<'_>,
        points: PyBuffer<f32>,
        rows: [[f64; 3]; 3],
        handedness: f32,
        width: usize,
        height: usize,
        params: ShaderParams,
    ) -> PyResult<Self> {
        let owned = positions(py, points, MAX_ANALYSIS_VERTICES)?;
        let shader = shader(params);
        detached(py, move || {
            Studio::new(owned, rows, handedness, width, height, shader)
        })?
        .map(Self)
        .ok_or_else(invalid)
    }

    fn bounds(&self, py: Python<'_>) -> PyResult<[f64; 4]> {
        detached(py, || self.0.bounds())
    }

    fn draw(
        &mut self,
        py: Python<'_>,
        faces: PyBuffer<i64>,
        normals: PyBuffer<f32>,
        middle: [f32; 2],
        scale: f32,
    ) -> PyResult<(usize, u64, usize)> {
        if !matches!(faces.shape(), [1..=MAX_FACES, 3])
            || normals.shape() != [faces.shape()[0], 3, 3]
            || !faces.is_c_contiguous()
            || !normals.is_c_contiguous()
        {
            return Err(invalid());
        }
        let mut ids = vec![[0; 3]; faces.shape()[0]];
        let mut corners = vec![[[0.0; 3]; 3]; faces.shape()[0]];
        faces.copy_to_slice(py, ids.as_flattened_mut())?;
        normals.copy_to_slice(py, corners.as_flattened_mut().as_flattened_mut())?;
        detached(py, || self.0.draw(&ids, &corners, middle, scale))?.ok_or_else(invalid)
    }

    fn finish<'py>(&self, py: Python<'py>) -> PyResult<(Bound<'py, PyByteArray>, bool)> {
        let mut painted = false;
        let buffer = PyByteArray::new_with(py, 4 * self.0.pixel_count(), |bytes| {
            painted = self.0.pack(bytemuck::cast_slice_mut(bytes));
            Ok(())
        })?;
        Ok((buffer, painted))
    }
}

/// Snapshot the bounded frame after the optional grid. No pointer into
/// mutable Python storage crosses the GIL release.
#[pyfunction]
pub(super) fn finish_studio_2x<'py>(
    py: Python<'py>,
    frame: PyBuffer<u8>,
    brightness: PyBuffer<f32>,
) -> PyResult<Bound<'py, PyBytes>> {
    use crate::cover_resize;
    let [height, width] = *brightness.shape() else {
        return Err(invalid());
    };
    if !cover_resize::supported(width, height)
        || frame.shape() != [2 * height, 2 * width, 4]
        || !frame.is_c_contiguous()
        || !brightness.is_c_contiguous()
    {
        return Err(invalid());
    }
    let mut pixels = vec![[0; 4]; width * height * 4];
    let mut weights = vec![0.0; width * height];
    frame.copy_to_slice(py, pixels.as_flattened_mut())?;
    brightness.copy_to_slice(py, &mut weights)?;
    let result = detached(py, move || {
        cover_resize::finish(&pixels, width, height, &weights)
    })?
    .ok_or_else(invalid)?;
    Ok(PyBytes::new(py, bytemuck::cast_slice(&result)))
}
