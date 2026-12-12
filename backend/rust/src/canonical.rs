//! Canonical grid hashes and the exact indexed sample for geometry-t0-v1.
//! Only the winning face order survives. No expanded triangle or seed buffer
//! crosses the Python boundary.

use sha2::{Digest, Sha256};
use std::cmp::Ordering;

pub use crate::{MAX_ANALYSIS_FACES as MAX_FACES, MAX_ANALYSIS_VERTICES as MAX_VERTICES};
type Face = [u32; 3];
type Signs = [i8; 3];
const FRAMES: [Signs; 4] = [[1, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]];
const ROW_BYTES: usize = 9 * size_of::<i64>();

#[derive(Debug)]
pub struct InvalidGeometry;

pub struct Geometry {
    pub physical: [[u8; 32]; 4],
    pub normalized: [[u8; 32]; 4],
    pub signs: Signs,
    pub faces: Vec<Face>,
    pub seed: u64,
}

// A point on a normalized unit-diagonal mesh is within 10,001 cells of
// the centre. Flipping the sign bit makes unsigned comparison identical
// to signed lexicographic x/y/z order. The hash still consumes little-endian i64.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Cell(u64);

impl Cell {
    fn new(point: [f64; 3], signs: Signs, offset: f64) -> Self {
        let mut key = 0;
        for axis in 0..3 {
            let value = (point[axis] * f64::from(signs[axis]) + offset).floor() as i16;
            key = (key << 16) | u64::from(value as u16 ^ 0x8000);
        }
        Self(key)
    }
}

fn serialize(cells: [Cell; 3]) -> [u8; ROW_BYTES] {
    let mut bytes = [0; ROW_BYTES];
    for (corner, cell) in cells.into_iter().enumerate() {
        for (axis, shift) in [32, 16, 0].into_iter().enumerate() {
            let value = ((cell.0 >> shift) as u16 ^ 0x8000) as i16;
            let start = (corner * 3 + axis) * 8;
            bytes[start..start + 8].copy_from_slice(&i64::from(value).to_le_bytes());
        }
    }
    bytes
}

// The source ordinal breaks grid ties exactly like stable lexsort. Keeping
// the original permutation also preserves distinct vertices in the same cell.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
struct Row {
    cells: [Cell; 3],
    source: u32,
    corners: [u8; 3],
}

impl Row {
    fn new(source: usize, cells: [Cell; 3], insensitive: bool) -> Self {
        let mut corners = [0u8, 1, 2];
        if insensitive {
            corners.sort_by_key(|&i| cells[i as usize]);
        } else {
            let first = (0..3).min_by_key(|&i| cells[i]).unwrap();
            corners.rotate_left(first);
        }
        Self {
            cells: corners.map(|i| cells[i as usize]),
            source: source as u32,
            corners,
        }
    }

    fn indices(&self, faces: &[Face]) -> Face {
        let input = faces[self.source as usize];
        self.corners.map(|i| input[i as usize])
    }
}

struct Sample {
    signs: Signs,
    faces: Vec<Face>,
    seed: u64,
}

impl Sample {
    fn preceded_by(&self, rows: &[Row], points: &[[f64; 3]]) -> bool {
        // The recipe compares unprefixed serialized bytes, not digests or
        // signed coordinates. Reconstruct only as far as the first difference.
        for (row, face) in rows.iter().zip(&self.faces) {
            let previous = face.map(|id| Cell::new(points[id as usize], self.signs, 0.0));
            match serialize(row.cells).cmp(&serialize(previous)) {
                Ordering::Less => return true,
                Ordering::Greater => return false,
                Ordering::Equal => {}
            }
        }
        false
    }
}

fn hash_rows(
    rows: &[Row],
    prefix: &[u8],
    scale: &[u8],
    sampling: bool,
) -> ([u8; 32], [u8; 32], Option<u64>) {
    let mut normalized = Sha256::new_with_prefix(prefix);
    let mut physical = normalized.clone().chain_update(scale).chain_update(b":");
    let mut seed = sampling.then(Sha256::new);
    let mut buffer = [[0u8; ROW_BYTES]; 128];
    for block in rows.chunks(buffer.len()) {
        for (out, row) in buffer.iter_mut().zip(block) {
            *out = serialize(row.cells);
        }
        let used = buffer[..block.len()].as_flattened();
        normalized.update(used);
        physical.update(used);
        if let Some(h) = &mut seed {
            h.update(used);
        }
    }
    let seed = seed.map(|h| u64::from_le_bytes(h.finalize()[..8].try_into().unwrap()));
    (
        physical.finalize().into(),
        normalized.finalize().into(),
        seed,
    )
}

/// Compute all four proper frames, both offsets and both winding policies.
/// Scale formatting belongs to the portable recipe and arrives as ASCII.
pub fn calculate(
    mut points: Vec<[f64; 3]>,
    faces: Vec<[i64; 3]>,
    step: f64,
    version: &[u8],
    scale: &[u8],
) -> Result<Geometry, InvalidGeometry> {
    if !step.is_finite()
        || step <= 0.0
        || !(1..=MAX_VERTICES).contains(&points.len())
        || !(1..=MAX_FACES).contains(&faces.len())
        || faces
            .as_flattened()
            .iter()
            .any(|&v| v < 0 || v >= points.len() as i64)
    {
        return Err(InvalidGeometry);
    }
    // Narrow only after validating the full Python index. Both the input and
    // the winning sample can then use twelve bytes per face.
    let faces: Vec<Face> = faces.into_iter().map(|f| f.map(|v| v as u32)).collect();
    for value in points.as_flattened_mut() {
        *value /= step;
        // Leave room for both signs and the half-cell offset before casting.
        if !(-32766.0..=32766.0).contains(value) {
            return Err(InvalidGeometry);
        }
    }
    let mut grid = Vec::with_capacity(points.len());
    let mut rows = Vec::with_capacity(faces.len());
    let mut physical = [[0xff; 32]; 4];
    let mut normalized = [[0xff; 32]; 4];
    let mut sample: Option<Sample> = None;
    for signs in FRAMES {
        for (offset_index, offset) in [0.0, 0.5].into_iter().enumerate() {
            grid.clear();
            grid.extend(points.iter().map(|&p| Cell::new(p, signs, offset)));
            for insensitive in [false, true] {
                rows.clear();
                rows.extend(
                    faces
                        .iter()
                        .enumerate()
                        .map(|(i, face)| Row::new(i, face.map(|v| grid[v as usize]), insensitive)),
                );
                rows.sort_unstable();
                let slot = 2 * usize::from(insensitive) + offset_index;
                let prefix = [version, &[b':', b'0' + slot as u8, b':']].concat();
                let sampling = insensitive
                    && offset_index == 0
                    && sample
                        .as_ref()
                        .is_none_or(|s| s.preceded_by(&rows, &points));
                let (p, n, seed) = hash_rows(&rows, &prefix, scale, sampling);
                physical[slot] = physical[slot].min(p);
                normalized[slot] = normalized[slot].min(n);
                if let Some(seed) = seed {
                    let mut ordered = sample.take().map(|s| s.faces).unwrap_or_default();
                    ordered.clear();
                    ordered.extend(rows.iter().map(|row| row.indices(&faces)));
                    sample = Some(Sample {
                        signs,
                        faces: ordered,
                        seed,
                    });
                }
            }
        }
    }
    let sample = sample.expect("the first unoriented base grid always supplies a sample");
    Ok(Geometry {
        physical,
        normalized,
        signs: sample.signs,
        faces: sample.faces,
        seed: sample.seed,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn orders_equal_keys_by_original_corner_and_face() {
        let cells = [[2, 1, 1], [1, 1, 2], [1, 2, 1], [0, 2, 3]];
        let faces = [[0, 1, 2], [3, 4, 5], [6, 7, 8], [9, 10, 11]];
        let order = |insensitive| {
            let mut rows: Vec<_> = cells
                .iter()
                .enumerate()
                .map(|(i, keys)| Row::new(i, keys.map(Cell), insensitive))
                .collect();
            rows.sort_unstable();
            rows.iter().map(|r| r.indices(&faces)).collect::<Vec<_>>()
        };
        assert_eq!(order(false), [[9, 10, 11], [1, 2, 0], [3, 4, 5], [6, 7, 8]]);
        assert_eq!(order(true), [[9, 10, 11], [1, 2, 0], [3, 4, 5], [6, 8, 7]]);
    }

    #[test]
    fn chooses_the_sample_by_little_endian_bytes() {
        let points = [[-1.0, 0.0, 0.0]; 3];
        let sample = Sample {
            signs: FRAMES[0],
            faces: vec![[0, 1, 2]],
            seed: 0,
        };
        let row = Row::new(0, [Cell::new([256.0, 0.0, 0.0], FRAMES[0], 0.0); 3], true);
        assert!(sample.preceded_by(&[row], &points));
        let tied = Row::new(0, [Cell::new(points[0], FRAMES[0], 0.0); 3], true);
        assert!(!sample.preceded_by(&[tied], &points));
    }
}
