//! Nearest samples in a stored surface cloud. Reuse the surface hierarchy,
//! but let SciPy resolve ties before a neighbor can influence the next ICP step.

use super::{Bounds, Error, Node, Point};

pub const TARGETS: usize = 512;
pub const MAX_SAMPLES: usize = 49 * 128;

pub struct Index {
    root: Node,
    ordered: Vec<(Point, i64)>,
}

pub struct Neighbors {
    pub distances: Vec<f64>,
    pub indices: Vec<i64>,
}

impl Index {
    pub fn build(points: &[Point]) -> Result<Self, Error> {
        if points.len() != TARGETS || !points.iter().flatten().all(|v| v.is_finite()) {
            return Err(Error::InvalidGeometry);
        }
        let bounds: Vec<_> = points.iter().map(|&p| Bounds { low: p, high: p }).collect();
        let mut ids: Vec<_> = (0..points.len()).collect();
        let root = Node::build(&mut ids, &bounds, None)?;
        let ordered = ids.into_iter().map(|i| (points[i], i as i64)).collect();
        Ok(Self { root, ordered })
    }

    pub fn query(&self, samples: &[Point]) -> Result<Option<Neighbors>, Error> {
        if !(1..=MAX_SAMPLES).contains(&samples.len())
            || !samples.iter().flatten().all(|v| v.is_finite())
        {
            return Err(Error::InvalidGeometry);
        }
        let mut distances = Vec::with_capacity(samples.len());
        let mut indices = Vec::with_capacity(samples.len());
        for &sample in samples {
            let mut hit = Hit {
                squared: f64::INFINITY,
                index: None,
            };
            hit.visit(&self.root, &self.ordered, sample);
            let Some(index) = hit.index else {
                return Ok(None);
            };
            distances.push(hit.squared.sqrt());
            indices.push(index);
        }
        Ok(Some(Neighbors { distances, indices }))
    }
}

// SciPy adds x, y, z in order. The surface verifier's NumPy dot product
// uses a different reduction. Pruning must follow the same order as the hits.
fn squared(a: Point, b: Point) -> f64 {
    let [x, y, z] = super::sub(a, b);
    x * x + y * y + z * z
}

struct Hit {
    squared: f64,
    index: Option<i64>,
}

impl Hit {
    fn visit(&mut self, node: &Node, points: &[(Point, i64)], sample: Point) {
        if let Some(children) = &node.split {
            let [left, right] = children.as_ref();
            let (a, b) = points.split_at(points.len() / 2);
            let bound = |bounds: Bounds| {
                let nearest = [0, 1, 2].map(|i| sample[i].max(bounds.low[i]).min(bounds.high[i]));
                squared(sample, nearest)
            };
            let mut branches = [
                (bound(left.bounds), left, a),
                (bound(right.bounds), right, b),
            ];
            if branches[0].0 > branches[1].0 {
                branches.swap(0, 1);
            }
            for (lower, child, slice) in branches {
                if lower <= self.squared {
                    self.visit(child, slice, sample);
                }
            }
        } else {
            for &(target, index) in points {
                let distance = squared(sample, target);
                if distance < self.squared {
                    self.squared = distance;
                    self.index = Some(index);
                } else if distance == self.squared {
                    self.index = None;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_original_sample_positions() {
        let points: [Point; TARGETS] = std::array::from_fn(|i| [(i ^ 119) as f64, 0.0, 0.0]);
        let index = Index::build(&points).unwrap();
        let hits = index
            .query(&[[119.0, 3.0, 4.0], points[511]])
            .unwrap()
            .unwrap();
        assert_eq!(hits.indices, [0, 511]);
        assert_eq!(hits.distances, [5.0, 0.0]);
    }

    #[test]
    fn defers_ties_across_branches() {
        let points: [Point; TARGETS] = std::array::from_fn(|i| [i as f64, 0.0, 0.0]);
        let index = Index::build(&points).unwrap();
        assert!(
            index
                .query(&[points[0], [255.5, 0.0, 0.0]])
                .unwrap()
                .is_none()
        );
    }
}
