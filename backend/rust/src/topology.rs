//! Position-only topology for facet measurements. Rendering keeps the original corners.
use std::collections::{HashMap, hash_map::Entry};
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

/// Remap independent corners onto the original first representative of each
/// weld key. Release the snapshot and mapping before building the edge table.
pub fn facet_topology(
    points: Vec<[f64; 3]>,
    faces: &mut [[i64; 3]],
    roots: &mut [i64],
) -> Result<Topology, &'static str> {
    if points.len() != faces.len() * 3 || !points.iter().flatten().all(|v| v.is_finite()) {
        return Err("invalid_facet_vertices");
    }
    // The bound below counts source corners, so require a permutation of
    // them. Reuse this scratch space for the actual weld.
    let mut mapping = vec![-1; points.len()];
    for &corner in faces.as_flattened() {
        let index = usize::try_from(corner).map_err(|_| "invalid_facet_index")?;
        let slot = mapping.get_mut(index).ok_or("invalid_facet_index")?;
        if *slot != -1 {
            return Err("invalid_facet_index");
        }
        *slot = 0;
    }
    // A closed surface has exactly 3F/2 distinct edges. Each connected
    // component contains a triangle or a self-loop, so it has at least as
    // many edges as vertices. Stop before disconnected facets grow the map.
    if !crate::weld::weld_into(&points, &mut mapping, points.len() / 2, |index| {
        index as i64
    }) {
        return Ok(Topology::NotWatertight);
    }
    drop(points);
    for corner in faces.as_flattened_mut() {
        *corner = mapping[*corner as usize];
    }
    drop(mapping);
    edge_roots(faces, roots)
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
    match edge_roots(faces, roots) {
        Ok(Topology::NotWatertight) => 0,
        Ok(Topology::InconsistentWinding) => 1,
        Ok(Topology::Closed) => 2,
        Err(_) => -1,
    }
}

// Link the higher root to the lower one, independent of edge traversal order.
// The first input face in each component fixes its signed volume origin.
fn edge_roots(faces: &[[i64; 3]], roots: &mut [i64]) -> Result<Topology, &'static str> {
    let count = faces.len();
    if roots.len() != count || count > u32::MAX as usize {
        return Err("invalid_facet_count");
    }
    for (index, slot) in roots.iter_mut().enumerate() {
        *slot = index as i64;
    }
    let edge_limit = count + count / 2;
    let mut edges = HashMap::<u64, Edge>::with_capacity(edge_limit);
    let mut unmatched = 0;
    let mut winding = true;
    for (index, &[a, b, c]) in faces.iter().enumerate() {
        for (u, v) in [(a, b), (b, c), (c, a)] {
            if u < 0 || v < 0 || u > u32::MAX as i64 || v > u32::MAX as i64 {
                return Err("invalid_facet_index");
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
                        return Ok(Topology::NotWatertight);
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
        if edges.len() > edge_limit {
            return Ok(Topology::NotWatertight);
        }
    }
    if unmatched != 0 {
        return Ok(Topology::NotWatertight);
    }
    if !winding {
        return Ok(Topology::InconsistentWinding);
    }
    for index in 0..count {
        roots[index] = root(roots, index) as i64;
    }
    Ok(Topology::Closed)
}
