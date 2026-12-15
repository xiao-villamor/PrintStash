//! Topology of welded facets and already indexed analysis surfaces.
pub mod indexed;
pub mod measurement;
#[cfg(feature = "python")]
pub(crate) mod translated;
pub(crate) use indexed::components;

#[cfg(feature = "prototypes")]
use std::slice;

#[cfg(feature = "prototypes")]
/// # Safety
/// The caller owns disjoint buffers of the indicated lengths. Output indices
/// preserve original corner order within each welded position.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_group_corners(
    positions: *const i32,
    corner_count: usize,
    vertex_count: usize,
    offsets: *mut i64,
    order: *mut i64,
) -> i32 {
    let positions = unsafe { slice::from_raw_parts(positions, corner_count) };
    let offsets = unsafe { slice::from_raw_parts_mut(offsets, vertex_count + 1) };
    let order = unsafe { slice::from_raw_parts_mut(order, corner_count) };
    offsets.fill(0);
    for &pos in positions {
        let v = pos as usize;
        if v >= vertex_count {
            return -1;
        }
        offsets[v + 1] += 1;
    }
    for i in 1..offsets.len() {
        offsets[i] += offsets[i - 1];
    }
    let mut cursor = offsets[..vertex_count].to_vec();
    for (index, &pos) in positions.iter().enumerate() {
        let slot = &mut cursor[pos as usize];
        order[*slot as usize] = index as i64;
        *slot += 1;
    }
    0
}

#[derive(Debug, PartialEq, Eq)]
pub enum Topology {
    NotWatertight,
    InconsistentWinding,
    Closed,
}

fn root(parent: &mut [i64], mut face: usize) -> usize {
    while parent[face] as usize != face {
        let next = parent[face] as usize;
        parent[face] = parent[next];
        face = next;
    }
    face
}

#[cfg(feature = "prototypes")]
/// # Safety
/// Return 0 for open/nonmanifold, 1 for inconsistent winding, 2 for closed.
/// For closed and consistently wound inputs, roots are the lowest input face
/// index per component. The caller owns disjoint triangle and root buffers.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_edge_roots(
    faces: *const [i64; 3],
    count: usize,
    roots: *mut i64,
) -> i32 {
    let faces = unsafe { slice::from_raw_parts(faces, count) };
    let roots = unsafe { slice::from_raw_parts_mut(roots, count) };
    match components(faces, faces.len() * 3, roots) {
        Ok(Topology::NotWatertight) => 0,
        Ok(Topology::InconsistentWinding) => 1,
        Ok(Topology::Closed) => 2,
        Err(_) => -1,
    }
}
