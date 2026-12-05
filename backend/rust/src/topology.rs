//! Stable corner grouping and exact indexed topology for isolated STL covers.
use std::collections::{HashMap, hash_map::Entry};
use std::slice;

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

struct Edge {
    first_face: u32,
    forward: bool,
    matched: bool,
}

fn root(parent: &mut [i64], mut face: usize) -> usize {
    while parent[face] as usize != face {
        let next = parent[face] as usize;
        parent[face] = parent[next];
        face = next;
    }
    face
}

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
    for (index, slot) in roots.iter_mut().enumerate() {
        *slot = index as i64;
    }
    let mut edges = HashMap::<u64, Edge>::with_capacity(count + count / 2);
    let mut unmatched = 0;
    let mut winding = true;
    for (index, &[a, b, c]) in faces.iter().enumerate() {
        for (u, v) in [(a, b), (b, c), (c, a)] {
            if u < 0 || v < 0 || u > u32::MAX as i64 || v > u32::MAX as i64 {
                return -1;
            }
            let key = ((u.min(v) as u64) << 32) | v.max(u) as u64;
            match edges.entry(key) {
                Entry::Vacant(slot) => {
                    slot.insert(Edge {
                        first_face: index as u32,
                        forward: u < v,
                        matched: false,
                    });
                    unmatched += 1;
                }
                Entry::Occupied(mut slot) => {
                    let edge = slot.get_mut();
                    if edge.matched {
                        return 0;
                    }
                    edge.matched = true;
                    unmatched -= 1;
                    winding &= u == v || edge.forward != (u < v);
                    let left = root(roots, edge.first_face as usize);
                    let right = root(roots, index);
                    roots[left.max(right)] = left.min(right) as i64;
                }
            }
        }
    }
    if unmatched != 0 {
        return 0;
    }
    if !winding {
        return 1;
    }
    for index in 0..count {
        roots[index] = root(roots, index) as i64;
    }
    2
}
