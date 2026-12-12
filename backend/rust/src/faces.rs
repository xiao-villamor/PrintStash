//! Fuse face normals and angle cosines using canonical float64 intermediates.
#[cfg(feature = "prototypes")]
use std::slice;

fn edge(a: [f32; 3], b: [f32; 3]) -> [f64; 3] {
    [
        f64::from(a[0]) - f64::from(b[0]),
        f64::from(a[1]) - f64::from(b[1]),
        f64::from(a[2]) - f64::from(b[2]),
    ]
}

fn dot(a: [f64; 3], b: [f64; 3]) -> f64 {
    (a[0] * b[0] + a[1] * b[1]) + a[2] * b[2]
}

fn unit(v: [f64; 3]) -> [f64; 3] {
    let len = dot(v, v).sqrt();
    let divisor = if len == 0.0 { 1.0 } else { len };
    v.map(|value| value / divisor)
}

/// Keep the cross product and the three dot products in the same order as
/// NumPy. The caller still clips and computes the angles on its NumPy build.
pub fn frame([a, b, c]: [[f32; 3]; 3]) -> ([f32; 3], [f64; 3]) {
    let [ab, bc, ca] = [edge(b, a), edge(c, b), edge(a, c)];
    let ac = ca.map(|value| -value);
    let cross = [
        ab[1] * ac[2] - ab[2] * ac[1],
        ab[2] * ac[0] - ab[0] * ac[2],
        ab[0] * ac[1] - ab[1] * ac[0],
    ];
    let normal = unit(cross).map(|value| value as f32);
    let [ab, bc, ca] = [unit(ab), unit(bc), unit(ca)];
    (normal, [-dot(ab, ca), -dot(bc, ab), -dot(ca, bc)])
}

#[cfg(feature = "prototypes")]
/// # Safety
/// All buffers have their stated lengths and are disjoint. Face indices are
/// already validated by geometry preparation.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_face_frame(
    vertices: *const [f32; 3],
    vertex_count: usize,
    faces: *const [i64; 3],
    face_count: usize,
    normals: *mut [f32; 3],
    cosines: *mut [f64; 3],
) {
    let vertices = unsafe { slice::from_raw_parts(vertices, vertex_count) };
    let faces = unsafe { slice::from_raw_parts(faces, face_count) };
    let normals = unsafe { slice::from_raw_parts_mut(normals, face_count) };
    let cosines = unsafe { slice::from_raw_parts_mut(cosines, face_count) };
    for ((&[a, b, c], normal), cosine) in faces.iter().zip(normals).zip(cosines) {
        (*normal, *cosine) = frame([
            vertices[a as usize],
            vertices[b as usize],
            vertices[c as usize],
        ]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_winding_and_handles_collapsed_edges() {
        let a = [0.0, 0.0, 0.0];
        let b = [3.0, 0.0, 0.0];
        let c = [0.0, 4.0, 0.0];
        assert_eq!(frame([a, b, c]), ([0.0, 0.0, 1.0], [0.0, 0.6, 0.8]));
        assert_eq!(frame([a, c, b]), ([0.0, 0.0, -1.0], [0.0, 0.8, 0.6]));
        assert_eq!(frame([a, b, b]), ([0.0; 3], [1.0, 0.0, 0.0]));
    }
}
