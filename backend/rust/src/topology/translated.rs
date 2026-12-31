//! Bounds for 3MF placements whose linear part is exactly the identity.
//! Addition of a fixed finite translation is monotone. Only referenced
//! extrema need translating, even when the source has unused positions.

use super::measurement::FacetVolume;
use fsum::FSum;

type Point = [f64; 3];

pub fn translation(matrix: [[f64; 4]; 4]) -> Option<Point> {
    let [
        [1.0, 0.0, 0.0, x],
        [0.0, 1.0, 0.0, y],
        [0.0, 0.0, 1.0, z],
        [0.0, 0.0, 0.0, 1.0],
    ] = matrix
    else {
        return None;
    };
    [x, y, z].iter().all(|v| v.is_finite()).then_some([x, y, z])
}

pub struct Resource {
    low: Point,
    high: Point,
    volume: FacetVolume,
}

impl Resource {
    /// The indexed topology pass already checked the corner domain. Retain
    /// one bit per vertex so a shared point is fetched only once.
    pub fn from_indexed(
        count: usize,
        faces: &[[i64; 3]],
        point: impl Fn(usize) -> Point,
        volume: FacetVolume,
    ) -> Self {
        let mut bits = vec![0_u64; count.div_ceil(64)];
        for &i in faces.as_flattened() {
            let index = i as usize;
            bits[index / 64] |= 1_u64 << (index % 64);
        }
        let mut low = [f64::INFINITY; 3];
        let mut high = [f64::NEG_INFINITY; 3];
        for (start, mut used) in bits.into_iter().enumerate() {
            while used != 0 {
                let p = point(start * 64 + used.trailing_zeros() as usize);
                used &= used - 1;
                for i in 0..3 {
                    low[i] = low[i].min(p[i]);
                    high[i] = high[i].max(p[i]);
                }
            }
        }
        Self { low, high, volume }
    }
}

/// Whole-scene closure takes precedence over winding. A translation has
/// determinant one, so each placement contributes its original signed value
/// in build order, including repeated parts and negative cavities.
pub fn place(
    resources: &[Resource],
    placements: &[(usize, Point)],
) -> Option<(Point, Point, FacetVolume)> {
    let mut low = [f64::INFINITY; 3];
    let mut high = [f64::NEG_INFINITY; 3];
    let mut total = FSum::new();
    let mut open = false;
    let mut inconsistent = false;
    for &(id, offset) in placements {
        let part = &resources[id];
        for i in 0..3 {
            low[i] = low[i].min(part.low[i] + offset[i]);
            high[i] = high[i].max(part.high[i] + offset[i]);
        }
        match part.volume {
            FacetVolume::NotWatertight => open = true,
            FacetVolume::InconsistentWinding => inconsistent = true,
            FacetVolume::Signed(value) => {
                total.add(value);
            }
        }
    }
    if (0..3).any(|i| !(high[i] - low[i]).is_finite()) {
        // The general placement owner classifies extreme numeric ranges.
        return None;
    }
    let volume = if open {
        FacetVolume::NotWatertight
    } else if inconsistent {
        FacetVolume::InconsistentWinding
    } else {
        FacetVolume::Signed(total.value() + 0.0)
    };
    Some((low, high, volume))
}
