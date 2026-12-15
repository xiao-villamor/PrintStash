//! Topology of welded facets and already indexed analysis surfaces.
pub mod indexed;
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

/// Independent corners are welded in source order. The returned scalar is
/// signed because shells can enclose cavities or be entirely inverted.
#[derive(Debug, PartialEq)]
pub enum FacetVolume {
    NotWatertight,
    InconsistentWinding,
    Signed(f64),
}

/// A mesh with one vertex slot per corner can still be indexed. Decline
/// that layout before including any unreferenced position in the bounds.
pub fn facet_measurements(
    points: Vec<[f64; 3]>,
    mut faces: Vec<[i64; 3]>,
) -> Result<Option<([f64; 3], FacetVolume)>, &'static str> {
    if !(1..=crate::MAX_ANALYSIS_FACES).contains(&faces.len()) || points.len() != faces.len() * 3 {
        return Err("invalid_facet_vertices");
    }
    let corners = faces.as_flattened_mut();
    let mut permutation = if corners.iter().copied().eq(0..points.len() as i64) {
        // The STL loader emits identity indices. The owned face buffer is
        // also the weld map. No membership bitmap or gather is needed.
        None
    } else {
        let mut mapping = vec![-1; points.len()];
        for &corner in corners.iter() {
            let index = usize::try_from(corner).map_err(|_| "invalid_facet_index")?;
            let slot = mapping.get_mut(index).ok_or("invalid_facet_index")?;
            if *slot != -1 {
                return Ok(None);
            }
            *slot = 0;
        }
        Some(mapping)
    };

    let mut low = points[0];
    let mut high = points[0];
    for point in &points {
        for axis in 0..3 {
            let value = point[axis];
            if !value.is_finite() {
                return Err("invalid_facet_vertices");
            }
            low[axis] = low[axis].min(value);
            high[axis] = high[axis].max(value);
        }
    }
    let extents = std::array::from_fn(|i| high[i] - low[i]);
    if !extents.iter().all(|v| v.is_finite()) {
        // The portable owner classifies invalid dimensions before topology.
        return Ok(None);
    }

    // A closed surface has 3F/2 distinct edges. Every component contains a
    // cycle or self-loop, so it has at most as many vertices as edges.
    // Dense IDs keep the edge table proportional to welded positions.
    let mut first = Vec::with_capacity(points.len() / 6);
    let inverse = permutation.as_deref_mut().unwrap_or(corners);
    if !crate::weld::weld_into(&points, inverse, points.len() / 2, |index| {
        let id = first.len() as i64;
        first.push(index as u32);
        id
    }) {
        return Ok(Some((extents, FacetVolume::NotWatertight)));
    }
    if let Some(mapping) = permutation {
        for corner in corners {
            *corner = mapping[*corner as usize];
        }
    }
    let mut roots = vec![0; faces.len()];
    let volume = match components(&faces, first.len(), &mut roots)? {
        Topology::NotWatertight => FacetVolume::NotWatertight,
        Topology::InconsistentWinding => FacetVolume::InconsistentWinding,
        Topology::Closed => FacetVolume::Signed(crate::volume::from_roots(&faces, &roots, |id| {
            points[first[id] as usize]
        })),
    };
    Ok(Some((extents, volume)))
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
