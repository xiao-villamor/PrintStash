//! Source-order signed surface integrals. Neither centering nor the weld
//! may change the coordinates used to measure a component.
use fsum::FSum;

const BATCH_FACES: usize = 4096;

type Point = [f64; 3];

fn term(triangle: [Point; 3], origin: Point) -> f64 {
    let [a, b, c] = triangle.map(|p| [p[0] - origin[0], p[1] - origin[1], p[2] - origin[2]]);
    let cross = (b[1] - a[1]) * (c[2] - b[2]) - (b[2] - a[2]) * (c[1] - b[1]);
    cross * (a[0] + b[0] + c[0])
}

// Reproduce the contiguous float64 reduction tree in NumPy's
// loops_utils.h.src. Even the location of the short tail matters for shells
// with opposite orientations. The eight lanes are independent of CPU ISA.
fn pairwise(values: &[f64]) -> f64 {
    if values.len() > 128 {
        let half = (values.len() / 2) & !7;
        let (left, right) = values.split_at(half);
        return pairwise(left) + pairwise(right);
    }
    let (rows, tail) = values.as_chunks::<8>();
    let Some((&first, rest)) = rows.split_first() else {
        return values.iter().fold(-0.0, |sum, x| sum + x);
    };
    let mut lanes = first;
    for row in rest {
        for (sum, &x) in lanes.iter_mut().zip(row) {
            *sum += x;
        }
    }
    let [a, b, c, d, e, f, g, h] = lanes;
    let left = (a + b) + (c + d);
    let right = (e + f) + (g + h);
    tail.iter().fold(left + right, |sum, x| sum + x)
}

/// The portable measurement divides *after* each batch, then uses math.fsum.
/// Keep the workspace independent of the total number of faces.
struct Integral {
    terms: Vec<f64>,
    totals: FSum,
}

impl Integral {
    fn new(faces: usize) -> Self {
        Self {
            terms: Vec::with_capacity(faces.min(BATCH_FACES)),
            totals: FSum::new(),
        }
    }

    fn push(&mut self, value: f64) {
        self.terms.push(value);
        if self.terms.len() == BATCH_FACES {
            self.flush();
        }
    }

    fn flush(&mut self) {
        let sum = pairwise(&self.terms);
        self.totals.add(sum / 6.0);
        self.terms.clear();
    }

    fn finish(mut self) -> f64 {
        if !self.terms.is_empty() {
            self.flush();
        }
        // Like math.fsum, return positive zero after exact cancellation.
        self.totals.value() + 0.0
    }
}

/// Only a closed, indexed surface with validated face and root indices may
/// reach this gather. Use the same first corner even for interleaved shells.
pub(crate) fn from_roots(faces: &[[i64; 3]], roots: &[i64], point: impl Fn(usize) -> Point) -> f64 {
    let mut volume = Integral::new(faces.len());
    for (&face, &root) in faces.iter().zip(roots) {
        let origin = point(faces[root as usize][0] as usize);
        volume.push(term(face.map(|i| point(i as usize)), origin));
    }
    volume.finish()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sparse_batches(terms: &[f64]) -> f64 {
        let mut sum = Integral::new(BATCH_FACES * terms.len());
        for &term in terms {
            sum.push(term);
            for _ in 1..BATCH_FACES {
                sum.push(0.0);
            }
        }
        sum.finish()
    }

    #[test]
    fn rounds_batch_totals_once() {
        assert_eq!(sparse_batches(&[6e-16, 6.0, 6e16]), 1e16 + 2.0);
        assert_eq!(sparse_batches(&[6e16, 6.0, -6e16]), 1.0);
        assert_eq!(sparse_batches(&[-0.0]).to_bits(), 0);
    }

    #[test]
    fn rejects_an_overflowing_partial() {
        let mut sum = Integral::new(2);
        sum.push(f64::MAX);
        sum.push(f64::MAX);
        assert!(!sum.finish().is_finite());
        assert!(!sparse_batches(&[1.76e308; 7]).is_finite());
    }
}
