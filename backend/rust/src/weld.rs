//! Measurement retains the first source vertex. Studio normals use sorted
//! position IDs on a separate, extent-relative grid.
use std::collections::HashMap;
#[cfg(feature = "prototypes")]
use std::slice;

// `!(MIN..MAX).contains(&value)` would send NaN to `i64::MIN`; this keeps
// the reference cast, which maps NaN to 0.
#[allow(clippy::manual_range_contains)]
pub(crate) fn coordinate(value: f64) -> i64 {
    let value = (value * 1e8).round_ties_even();
    if value >= 9_223_372_036_854_775_808.0 || value < -9_223_372_036_854_775_808.0 {
        i64::MIN
    } else {
        value as i64
    }
}

/// Scan in source order. The quantized key is used only for equality. The
/// caller chooses whether to retain the vertex index or compact the positions.
/// Stop as soon as the number of distinct positions exceeds the caller's limit.
pub(crate) fn weld_into(
    points: &[[f64; 3]],
    inverse: &mut [i64],
    limit: usize,
    mut first: impl FnMut(usize) -> i64,
) -> bool {
    // Closed triangle meshes normally have about six corners per position.
    // Avoid reserving one hash table slot for every single source corner.
    let mut keys = HashMap::with_capacity(points.len() / 6);
    for (index, (&point, mapped)) in points.iter().zip(inverse).enumerate() {
        *mapped = *keys
            .entry(point.map(coordinate))
            .or_insert_with(|| first(index));
        if keys.len() > limit {
            return false;
        }
    }
    true
}

/// Match the lexicographic ranks produced by NumPy's sorted unique keys.
/// A centered mesh normally spans about 100,000 steps. The fixed-width
/// encoding preserves order across axes without a min/max pass or a second
/// coordinate array. Leave coordinates outside this domain to the reference.
pub fn render_ids(points: Vec<[f32; 3]>, step: f32) -> Option<Vec<i64>> {
    const BIAS: i32 = 1 << 20;
    let mut keys = Vec::with_capacity(points.len());
    for (index, point) in points.into_iter().enumerate() {
        let mut key = 0u64;
        for value in point {
            let cell = (value / step).round_ties_even();
            if !(-(BIAS as f32)..BIAS as f32).contains(&cell) {
                return None;
            }
            key = (key << 21) | (cell as i32 + BIAS) as u64;
        }
        keys.push((key, index));
    }

    // The points snapshot has been released before allocating the inverse.
    keys.sort_unstable_by_key(|&(key, _)| key);
    let mut ids = vec![0; keys.len()];
    for (id, group) in keys.chunk_by(|a, b| a.0 == b.0).enumerate() {
        for &(_, index) in group {
            ids[index] = id as i64;
        }
    }
    Some(ids)
}

#[cfg(feature = "prototypes")]
/// # Safety
/// Input points are finite (validated by the production geometry owner). The
/// three input/output buffers have `count` elements and do not overlap.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_weld(
    points: *const [f64; 3],
    count: usize,
    first: *mut i64,
    inverse: *mut i64,
) -> usize {
    let points = unsafe { slice::from_raw_parts(points, count) };
    let first = unsafe { slice::from_raw_parts_mut(first, count) };
    let inverse = unsafe { slice::from_raw_parts_mut(inverse, count) };
    let mut next = 0;
    let complete = weld_into(points, inverse, count, |index| {
        let id = next as i64;
        first[next] = index as i64;
        next += 1;
        id
    });
    debug_assert!(complete);
    next
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scatters_sorted_ranks_back_to_source_order() {
        let points = vec![
            [0.0, 0.0, 2.0],
            [0.0, -1.0, 3.0],
            [0.0, 0.0, 1.5],
            [-1.0, 3.0, 2.0],
            [0.0, 0.0, -1.0],
        ];
        assert_eq!(render_ids(points, 1.0), Some(vec![3, 1, 3, 0, 2]));
    }

    #[test]
    fn never_truncates_cells_outside_the_packed_grid() {
        for x in [-1_048_577.0, 1_048_576.0, f32::NAN, f32::INFINITY] {
            assert_eq!(render_ids(vec![[0.0, x, 0.0]], 1.0), None);
        }
    }
}
