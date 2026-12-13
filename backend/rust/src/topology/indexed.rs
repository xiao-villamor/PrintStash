//! Edge statistics of the cleaned surface used for fingerprints and verification.
//! Even an open surface needs its Euler characteristic and winding flag.

use crate::{MAX_ANALYSIS_FACES, MAX_ANALYSIS_VERTICES};

#[derive(Clone, Copy)]
enum Incidence {
    Unseen,
    Single(bool),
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
    // bit so a complete triangle needs twelve bytes in the adjacency list.
    let mut adjacent = vec![0_u32; faces.len() * 3];
    for &face in faces {
        for (u, v) in sides(face) {
            let slot = &mut ends[u.min(v) as usize];
            adjacent[*slot as usize] = ((u.max(v) as u32) << 1) | u32::from(u < v);
            *slot += 1;
        }
    }

    let mut seen = vec![Incidence::Unseen; vertices];
    let mut distinct = 0;
    let mut singles = 0;
    let mut manifold = true;
    let mut consistent = true;
    let mut begin = 0;
    for end in ends {
        let group = &adjacent[begin..end as usize];
        for &edge in group {
            let state = &mut seen[(edge >> 1) as usize];
            let forward = edge & 1 != 0;
            match *state {
                Incidence::Unseen => {
                    distinct += 1;
                    singles += 1;
                    *state = Incidence::Single(forward);
                }
                Incidence::Single(first) => {
                    singles -= 1;
                    consistent &= first != forward;
                    *state = Incidence::Paired;
                }
                Incidence::Paired => manifold = false,
            }
        }
        // Clear only the entries touched by this group.
        for &edge in group {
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

    #[test]
    fn rejects_invalid_surface_indices() {
        for index in [-1, 3, 1_i64 << 32, i64::MAX] {
            assert!(count(&[[0, 1, index]], 3).is_err());
        }
        assert!(count(&[], 3).is_err());
        assert!(count(&[[0, 1, 2]], MAX_ANALYSIS_VERTICES + 1).is_err());
    }
}
