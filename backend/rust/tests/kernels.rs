//! Exercise the experimental ABI with synthetic geometry and caller-owned buffers.
use std::mem::MaybeUninit;

use printstash_native::{cover_spans, cover_visibility, faces, streaming_depth, topology, weld};

#[test]
fn groups_corners_in_source_order() {
    let positions = [2, 0, 2, 1, 0];
    let mut offsets = [0; 4];
    let mut order = [0; 5];
    let status = unsafe {
        topology::stl_group_corners(
            positions.as_ptr(),
            5,
            3,
            offsets.as_mut_ptr(),
            order.as_mut_ptr(),
        )
    };
    assert_eq!(status, 0);
    assert_eq!(offsets, [0, 2, 3, 5]);
    assert_eq!(order, [1, 4, 3, 0, 2]);
}

#[test]
fn weld_preserves_first_representative() {
    let points = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1e-10, 0.0, 0.0]];
    let mut first = [0; 3];
    let mut inverse = [0; 3];
    let count = unsafe {
        weld::stl_weld(
            points.as_ptr(),
            points.len(),
            first.as_mut_ptr(),
            inverse.as_mut_ptr(),
        )
    };
    assert_eq!(&first[..count], [0, 1]);
    assert_eq!(inverse, [0, 1, 0]);
}

#[test]
fn finds_lowest_root_of_closed_tetrahedron() {
    let triangles = [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]];
    let mut roots = [0; 4];
    let result = unsafe {
        topology::stl_edge_roots(triangles.as_ptr(), triangles.len(), roots.as_mut_ptr())
    };
    assert_eq!(result, 2);
    assert_eq!(roots, [0, 0, 0, 0]);
}

#[test]
fn prepares_face_frame_for_right_triangle() {
    let vertices = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]];
    let triangles = [[0, 1, 2]];
    let mut normals = [[0.0; 3]];
    let mut cosines = [[0.0; 3]];
    unsafe {
        faces::stl_face_frame(
            vertices.as_ptr(),
            vertices.len(),
            triangles.as_ptr(),
            triangles.len(),
            normals.as_mut_ptr(),
            cosines.as_mut_ptr(),
        );
    }
    assert_eq!(normals, [[0.0, 0.0, 1.0]]);
    let diagonal = 1.0 / 2.0_f64.sqrt();
    assert_eq!(cosines, [[0.0, diagonal, diagonal]]);
}

#[test]
fn fused_visibility_matches_batched_visibility_at_depth_tie() {
    let triangle = [[0.0, 0.0, 1.0], [2.0, 0.0, 1.0], [0.0, 2.0, 1.0]];
    let triangles = [triangle; 2];
    let bounds = [[0, 1, 0, 1]; 2];
    let denominator = [4.0; 2];
    let mut depth = [f64::INFINITY; 4];
    let mut faces = [-1; 4];
    let mut weights = [MaybeUninit::uninit(); 4];
    let candidates = unsafe {
        cover_visibility::stl_cover_visibility(
            triangles.as_ptr(),
            bounds.as_ptr(),
            denominator.as_ptr(),
            triangles.len(),
            2,
            4,
            depth.as_mut_ptr(),
            faces.as_mut_ptr(),
            weights.as_mut_ptr(),
        )
    };
    let mut spans = [cover_spans::Span::default(); 4];
    let mut reference_depth = [f64::INFINITY; 4];
    let mut slots = [-1; 4];
    let mut reference_faces = [[0; 2]; 4];
    let mut reference_weights = [[0.0; 3]; 4];
    let count = unsafe {
        let span_ptr = spans.as_mut_ptr();
        let rows = cover_spans::stl_cover_spans(
            triangles.as_ptr(),
            bounds.as_ptr(),
            triangles.len(),
            span_ptr,
            spans.len(),
        );
        cover_spans::stl_cover_depth(
            triangles.as_ptr(),
            denominator.as_ptr(),
            triangles.len(),
            span_ptr,
            rows,
            2,
            4,
            reference_depth.as_mut_ptr(),
            slots.as_mut_ptr(),
            reference_faces.as_mut_ptr(),
            reference_weights.as_mut_ptr(),
            reference_faces.len(),
        )
    };
    assert_eq!(count, 3);
    assert_eq!(candidates, 8);
    assert_eq!(depth, reference_depth);
    assert_eq!(faces, [0, 0, 0, -1]);
    for (&[pixel, face], reference_weight) in reference_faces[..count].iter().zip(reference_weights)
    {
        assert_eq!(faces[pixel as usize], face as i32);
        assert_eq!(
            unsafe { weights[pixel as usize].assume_init() },
            reference_weight
        );
    }
}

#[test]
fn streams_depth_without_retaining_scratch_values() {
    let triangles = [[[0.0, 0.0, 1.0], [2.0, 0.0, 1.0], [0.0, 2.0, 1.0]]];
    let denominator = [4.0];
    let boxes = [[0, 0, 0, 2, 4, 0]];
    let mut depth = [f32::INFINITY; 4];
    let mut scratch = [f64::INFINITY; 4];
    let mut touched = [0; 4];
    unsafe {
        streaming_depth::stl_depth_boxes(
            triangles.as_ptr(),
            denominator.as_ptr(),
            triangles.len(),
            boxes.as_ptr(),
            boxes.len(),
            2,
            4,
            depth.as_mut_ptr(),
            scratch.as_mut_ptr(),
            touched.as_mut_ptr(),
        )
    };
    assert_eq!(depth, [1.0, 1.0, 1.0, f32::INFINITY]);
    assert_eq!(scratch, [f64::INFINITY; 4]);
}

#[cfg(unix)]
#[test]
fn reads_ascii_facets_from_owned_descriptor() {
    use std::{
        io::{Seek, Write},
        os::fd::IntoRawFd,
    };
    let mut source = tempfile::tempfile().unwrap();
    source.write_all(b"solid x\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid x\n").unwrap();
    source.rewind().unwrap();
    let reader = unsafe {
        printstash_native::ascii::stl_ascii_open(
            source.into_raw_fd(),
            128,
            16,
            512,
            2,
            1_000_000_000,
        )
    };
    assert!(!reader.is_null());
    let mut output = [[0.0; 9]; 2];
    let count = unsafe {
        let count =
            printstash_native::ascii::stl_ascii_next(reader, output.as_mut_ptr(), output.len());
        printstash_native::ascii::stl_ascii_close(reader);
        count
    };
    assert_eq!(count, 1);
    assert_eq!(output[0], [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0]);
}
