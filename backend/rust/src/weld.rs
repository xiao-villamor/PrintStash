//! Preserve the first source vertex for each quantized key.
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
