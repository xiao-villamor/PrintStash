//! Preserve the first source vertex for each quantized key.
use std::collections::{HashMap, hash_map::Entry};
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
    let mut keys = HashMap::<[i64; 3], i64>::with_capacity(count);
    let mut next = 0;
    for (index, (&point, mapped)) in points.iter().zip(inverse).enumerate() {
        let key = point.map(coordinate);
        *mapped = match keys.entry(key) {
            Entry::Occupied(entry) => *entry.get(),
            Entry::Vacant(entry) => {
                let id = next as i64;
                first[next] = index as i64;
                entry.insert(id);
                next += 1;
                id
            }
        };
    }
    next
}
