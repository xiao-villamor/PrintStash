//! Edge statistics of the cleaned surface used for fingerprints and verification.
//! Even an open surface needs its Euler characteristic and winding flag.

use crate::{MAX_ANALYSIS_FACES, MAX_ANALYSIS_VERTICES};

#[derive(Clone, Copy)]
enum Incidence<T> {
    Unseen,
    Single(bool, T),
    Paired,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Edges {
    pub distinct: usize,
    pub watertight: bool,
    pub winding_consistent: bool,
}

fn sides([a, b, c]: [i64; 3]) -> [(i64, i64); 3] {
    [(a, b), (b, c), (c, a)]
}

/// Group directed edges by the smaller vertex, then count by the larger
/// vertex within each group. Both work and storage are linear, including
/// for a high-degree vertex or thousands of copies of the same triangle.
pub fn count(faces: &[[i64; 3]], vertices: usize) -> Result<Edges, &'static str> {
    summarize(faces, vertices, |_| (), |_, _| {}, false)
}

/// The volume integral additionally needs the first face in each component.
/// Use the same bounded adjacency table. No face numbers are allocated when
/// only counts are requested. Like Trimesh, the integral treats a collapsed
/// side (a,a) as its own reverse; the cleaned fingerprint has no such sides.
pub(crate) fn components(
    faces: &[[i64; 3]],
    vertices: usize,
    roots: &mut [i64],
) -> Result<super::Topology, &'static str> {
    if roots.len() != faces.len() {
        return Err("invalid_facet_count");
    }
    for (index, slot) in roots.iter_mut().enumerate() {
        *slot = index as i64;
    }
    let edges = summarize(
        faces,
        vertices,
        |face| face as u32,
        |first, second| {
            let left = super::root(roots, first as usize);
            let right = super::root(roots, second as usize);
            // The original face order fixes the volume origin independently
            // of the order in which the grouped edges are traversed.
            roots[left.max(right)] = left.min(right) as i64;
        },
        true,
    )?;
    if !edges.watertight {
        return Ok(super::Topology::NotWatertight);
    }
    if !edges.winding_consistent {
        return Ok(super::Topology::InconsistentWinding);
    }
    for index in 0..roots.len() {
        roots[index] = super::root(roots, index) as i64;
    }
    Ok(super::Topology::Closed)
}

fn summarize<T: Copy + Default>(
    faces: &[[i64; 3]],
    vertices: usize,
    owner: impl Fn(usize) -> T,
    mut join: impl FnMut(T, T),
    reverse_loops: bool,
) -> Result<Edges, &'static str> {
    if !(1..=MAX_ANALYSIS_FACES).contains(&faces.len())
        || !(1..=MAX_ANALYSIS_VERTICES).contains(&vertices)
    {
        return Err("invalid_indexed_edges");
    }
    let mut ends = vec![0_u32; vertices];
    for &face in faces {
        if face.iter().any(|&v| v < 0 || v >= vertices as i64) {
            return Err("invalid_indexed_edges");
        }
        for (u, v) in sides(face) {
            ends[u.min(v) as usize] += 1;
        }
    }
    let mut start = 0;
    for end in &mut ends {
        let degree = *end;
        *end = start;
        start += degree;
    }
    // At most six million incidences. Store the direction in the low
    // bit. Counts cost four bytes per side, connected components eight.
    let mut adjacent = vec![(0_u32, T::default()); faces.len() * 3];
    for (i, &face) in faces.iter().enumerate() {
        for (u, v) in sides(face) {
            let slot = &mut ends[u.min(v) as usize];
            adjacent[*slot as usize] = (((u.max(v) as u32) << 1) | u32::from(u < v), owner(i));
            *slot += 1;
        }
    }

    let mut seen = vec![Incidence::Unseen; vertices];
    let mut distinct = 0;
    let mut singles = 0;
    let mut manifold = true;
    let mut consistent = true;
    let mut begin = 0;
    for (vertex, end) in ends.into_iter().enumerate() {
        let group = &adjacent[begin..end as usize];
        for &(edge, face) in group {
            let state = &mut seen[(edge >> 1) as usize];
            let forward = edge & 1 != 0;
            match *state {
                Incidence::Unseen => {
                    distinct += 1;
                    singles += 1;
                    *state = Incidence::Single(forward, face);
                }
                Incidence::Single(first, other) => {
                    singles -= 1;
                    consistent &=
                        first != forward || (reverse_loops && (edge >> 1) as usize == vertex);
                    join(other, face);
                    *state = Incidence::Paired;
                }
                Incidence::Paired => manifold = false,
            }
        }
        // Clear only the entries touched by this group.
        for &(edge, _) in group {
            seen[(edge >> 1) as usize] = Incidence::Unseen;
        }
        begin = end as usize;
    }
    Ok(Edges {
        distinct,
        watertight: manifold && singles == 0,
        winding_consistent: manifold && consistent,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_open_closed_and_nonmanifold_edges() {
        let solid = [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]];
        for (faces, expected) in [
            (&solid[..], (6, true, true)),
            (&solid[..3], (6, false, true)),
            (&[[0, 1, 2], [0, 1, 3]], (5, false, false)),
            (&[[0, 1, 2]; 2], (3, true, false)),
            (&[[0, 1, 2]; 3], (3, false, false)),
        ] {
            let edges = count(faces, 4).unwrap();
            assert_eq!(
                (edges.distinct, edges.watertight, edges.winding_consistent),
                expected
            );
        }
    }

    const INTERLEAVED: [[i64; 3]; 8] = [
        [4, 6, 5],
        [0, 2, 1],
        [4, 5, 7],
        [0, 1, 3],
        [4, 7, 6],
        [0, 3, 2],
        [5, 6, 7],
        [1, 2, 3],
    ];

    #[test]
    fn component_origins_follow_face_order() {
        let mut roots = [0; 8];
        assert_eq!(
            components(&INTERLEAVED, 8, &mut roots),
            Ok(super::super::Topology::Closed)
        );
        assert_eq!(roots, [0, 1, 0, 1, 0, 1, 0, 1]);
    }

    #[test]
    fn a_reversed_face_invalidates_the_component_winding() {
        let mut faces = INTERLEAVED;
        faces[1].reverse();
        assert_eq!(
            components(&faces, 8, &mut [0; 8]),
            Ok(super::super::Topology::InconsistentWinding)
        );
    }

    #[test]
    fn an_open_surface_takes_precedence_over_a_winding_conflict() {
        let mut faces = INTERLEAVED;
        faces[1].reverse();
        assert_eq!(
            components(&faces[..7], 8, &mut [0; 7]),
            Ok(super::super::Topology::NotWatertight)
        );
    }

    #[test]
    fn component_scan_rejects_an_out_of_range_vertex() {
        assert!(components(&INTERLEAVED, 7, &mut [0; 8]).is_err());
    }

    #[test]
    fn component_scan_requires_one_slot_per_face() {
        assert!(components(&INTERLEAVED, 8, &mut [0; 7]).is_err());
    }

    #[test]
    fn a_collapsed_side_is_its_own_reverse_for_volume() {
        let faces = [[0, 0, 1], [0, 0, 2]];
        let mut roots = [0; 2];
        assert_eq!(
            components(&faces, 3, &mut roots),
            Ok(super::super::Topology::Closed)
        );
        assert_eq!(roots, [0, 0]);
        assert!(!count(&faces, 3).unwrap().winding_consistent);
    }

    #[test]
    fn rejects_invalid_surface_indices() {
        for index in [-1, 3, 1_i64 << 32, i64::MAX] {
            assert!(count(&[[0, 1, index]], 3).is_err());
        }
        assert!(count(&[], 3).is_err());
        assert!(count(&[[0, 1, 2]], MAX_ANALYSIS_VERTICES + 1).is_err());
    }
}
