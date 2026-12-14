//! One studio batch on a supervised worker's private frame. Keep the GIL
//! throughout the draw. No exporter is consulted once the slices exist.

use pyo3::{buffer::PyBuffer, exceptions::PyValueError, prelude::*};

use super::{ShaderParams, guarded, shader};
use crate::cover::{self, MAX_FACES, MAX_HEIGHT, MAX_WIDTH};

fn invalid() -> PyErr {
    PyValueError::new_err("invalid_cover_batch")
}

#[pyfunction]
pub(super) fn raster_cover(
    triangles: PyBuffer<f32>,
    normals: PyBuffer<f64>,
    depth: PyBuffer<f64>,
    image: PyBuffer<u8>,
    params: ShaderParams,
) -> PyResult<Option<(u64, usize)>> {
    if !matches!(triangles.shape(), [1..=MAX_FACES, 3, 3])
        || normals.shape() != triangles.shape()
        || !matches!(depth.shape(), [1..=MAX_HEIGHT, 1..=MAX_WIDTH])
        || image.shape() != [depth.shape()[0], depth.shape()[1], 3]
        || depth.readonly()
        || image.readonly()
    {
        return Err(invalid());
    }
    let width = depth.shape()[1];
    let pixels = depth.shape()[0] * width;
    let faces = triangles.shape()[0];
    let tri = triangles.as_slice_ptr().ok_or_else(invalid)?;
    let nrm = normals.as_slice_ptr().ok_or_else(invalid)?;
    let dep = depth.as_slice_ptr().ok_or_else(invalid)?;
    let rgb = image.as_slice_ptr().ok_or_else(invalid)?;
    if tri.len() != faces * 9
        || nrm.len() != faces * 9
        || dep.len() != pixels
        || rgb.len() != pixels * 3
    {
        return Err(invalid());
    }
    let regions = [
        (depth.buf_ptr() as usize, depth.len_bytes()),
        (image.buf_ptr() as usize, image.len_bytes()),
        (triangles.buf_ptr() as usize, triangles.len_bytes()),
        (normals.buf_ptr() as usize, normals.len_bytes()),
    ];
    // Both outputs must be disjoint from all other data. The two immutable
    // inputs may overlap, in which case they still cannot alias an output.
    for (i, &(left, size)) in regions[..2].iter().enumerate() {
        for &(right, len) in &regions[i + 1..] {
            if left < right.saturating_add(len) && right < left.saturating_add(size) {
                return Err(invalid());
            }
        }
    }
    let shader = shader(params);
    guarded(|| {
        // SAFETY: PyBuffer pins aligned, typed contiguous arrays. Shapes and
        // element counts cover exactly the rows below. Both outputs are
        // writable and disjoint. Only this worker accesses the arrays and
        // the GIL is held without Python calls for the lifetime of the slices.
        let (triangles, normals, depth, image) = unsafe {
            (
                std::slice::from_raw_parts(tri.cast::<[[f32; 3]; 3]>().as_ptr(), faces),
                std::slice::from_raw_parts(nrm.cast::<[[f64; 3]; 3]>().as_ptr(), faces),
                std::slice::from_raw_parts_mut(dep.cast::<f64>().as_ptr(), pixels),
                std::slice::from_raw_parts_mut(rgb.cast::<[u8; 3]>().as_ptr(), pixels),
            )
        };
        cover::draw(triangles, normals, width, depth, image, shader)
    })
}
