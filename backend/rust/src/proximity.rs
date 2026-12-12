//! Exact closest points on an admitted, cleaned triangle mesh.
//!
//! The reference visits a nearby leaf first for an upper bound, then proves
//! the result in left-to-right order. Both visits count towards the work
//! limit. Stable median splits and strict improvements preserve ties in ICP.

use std::time::Instant;

pub mod cloud;

pub type Point = [f64; 3];
pub type Triangle = [Point; 3];
const LEAF: usize = 32;

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    Deadline,
    WorkLimit,
    InvalidGeometry,
}

fn check(deadline: Option<Instant>) -> Result<(), Error> {
    if deadline.is_some_and(|end| Instant::now() >= end) {
        return Err(Error::Deadline);
    }
    Ok(())
}

fn sub(a: Point, b: Point) -> Point {
    [0, 1, 2].map(|i| a[i] - b[i])
}

// NumPy's contiguous three-term einsum reduces the even lanes first.
// The adapter checks this on the running numeric stack before using us.
fn dot(a: Point, b: Point) -> f64 {
    (a[0] * b[0] + a[2] * b[2]) + a[1] * b[1]
}

struct Hit {
    squared: f64,
    point: Point,
}

fn project(p: Point, [a, b, c]: Triangle) -> Hit {
    let ab = sub(b, a);
    let ac = sub(c, a);
    let n = [
        ab[1] * ac[2] - ab[2] * ac[1],
        ab[2] * ac[0] - ab[0] * ac[2],
        ab[0] * ac[1] - ab[1] * ac[0],
    ];
    // Use |ab x ac|² even on narrow facets, where d00*d11-d01² cancels.
    let nn = dot(n, n);
    let h = dot(sub(p, a), n) / nn;
    let projected = [0, 1, 2].map(|i| p[i] - h * n[i]);
    let ap = sub(projected, a);
    let d20 = dot(ap, ab);
    let d21 = dot(ap, ac);
    let d01 = dot(ab, ac);
    let v = (dot(ac, ac) * d20 - d01 * d21) / nn;
    let w = (dot(ab, ab) * d21 - d01 * d20) / nn;
    let mut best = Hit {
        squared: if v >= 0.0 && w >= 0.0 && v + w <= 1.0 {
            h * h * nn
        } else {
            f64::INFINITY
        },
        point: projected,
    };
    for (first, second) in [(a, b), (b, c), (c, a)] {
        let edge = sub(second, first);
        let t = (dot(sub(p, first), edge) / dot(edge, edge)).clamp(0.0, 1.0);
        let point = [0, 1, 2].map(|i| first[i] + t * edge[i]);
        let delta = sub(p, point);
        let squared = dot(delta, delta);
        if squared < best.squared {
            best = Hit { squared, point };
        }
    }
    best
}

#[derive(Clone, Copy)]
struct Bounds {
    low: Point,
    high: Point,
}

impl Bounds {
    fn empty() -> Self {
        Self {
            low: [f64::INFINITY; 3],
            high: [f64::NEG_INFINITY; 3],
        }
    }

    fn extend(&mut self, p: Point) {
        for (i, value) in p.into_iter().enumerate() {
            self.low[i] = self.low[i].min(value);
            self.high[i] = self.high[i].max(value);
        }
    }

    fn distance_squared(&self, p: Point) -> f64 {
        let delta = [0, 1, 2].map(|i| (self.low[i] - p[i]).max(p[i] - self.high[i]).max(0.0));
        dot(delta, delta)
    }
}

struct Node {
    bounds: Bounds,
    split: Option<Box<[Node; 2]>>,
}

impl Node {
    fn build(
        ids: &mut [usize],
        bounds: &[Bounds],
        deadline: Option<Instant>,
    ) -> Result<Self, Error> {
        check(deadline)?;
        let mut region = Bounds::empty();
        let mut centers = Bounds::empty();
        for &id in ids.iter() {
            let b = bounds[id];
            region.extend(b.low);
            region.extend(b.high);
            centers.extend([0, 1, 2].map(|i| (b.low[i] + b.high[i]) / 2.0));
        }
        let split = if ids.len() <= LEAF {
            None
        } else {
            let span = sub(centers.high, centers.low);
            let mut axis = 0;
            for i in 1..3 {
                if span[i] > span[axis] {
                    axis = i;
                }
            }
            let center = |i: usize| (bounds[i].low[axis] + bounds[i].high[axis]) / 2.0;
            ids.sort_by(|&a, &b| center(a).partial_cmp(&center(b)).unwrap());
            let (left, right) = ids.split_at_mut(ids.len() / 2);
            Some(Box::new([
                Self::build(left, bounds, deadline)?,
                Self::build(right, bounds, deadline)?,
            ]))
        };
        Ok(Self {
            bounds: region,
            split,
        })
    }

    fn visit(&self, search: &mut Search<'_>, ids: &[usize], seed: bool) -> Result<(), Error> {
        if self.bounds.distance_squared(search.point) > search.best.squared + 1e-20 {
            return Ok(());
        }
        if let Some(children) = &self.split {
            let [left, right] = children.as_ref();
            let (a, b) = ids.split_at(ids.len() / 2);
            if seed {
                return if left.bounds.distance_squared(search.point)
                    <= right.bounds.distance_squared(search.point)
                {
                    left.visit(search, a, true)
                } else {
                    right.visit(search, b, true)
                };
            }
            left.visit(search, a, false)?;
            return right.visit(search, b, false);
        }
        check(search.deadline)?;
        *search.remaining = search
            .remaining
            .checked_sub(ids.len())
            .ok_or(Error::WorkLimit)?;
        for &id in ids {
            let hit = project(search.point, search.triangles[id]);
            if hit.squared < search.best.squared {
                search.best = hit;
            }
        }
        Ok(())
    }
}

struct Search<'a> {
    point: Point,
    triangles: &'a [Triangle],
    best: Hit,
    remaining: &'a mut usize,
    deadline: Option<Instant>,
}

pub struct Index {
    triangles: Vec<Triangle>,
    order: Vec<usize>,
    root: Node,
}

impl Index {
    pub fn build(triangles: Vec<Triangle>, deadline: Option<Instant>) -> Result<Self, Error> {
        check(deadline)?;
        if triangles.is_empty() {
            return Err(Error::InvalidGeometry);
        }
        let mut bounds = Vec::with_capacity(triangles.len());
        for (i, tri) in triangles.iter().enumerate() {
            if i.is_multiple_of(4096) {
                check(deadline)?;
            }
            let mut b = Bounds::empty();
            for &p in tri {
                if !p.iter().all(|v| v.is_finite()) {
                    return Err(Error::InvalidGeometry);
                }
                b.extend(p);
            }
            bounds.push(b);
        }
        let mut order: Vec<_> = (0..triangles.len()).collect();
        let root = Node::build(&mut order, &bounds, deadline)?;
        Ok(Self {
            triangles,
            order,
            root,
        })
    }

    pub fn closest(
        &self,
        points: &[Point],
        mut remaining: usize,
        deadline: Option<Instant>,
    ) -> Result<(Vec<f64>, Vec<Point>), Error> {
        let mut distances = Vec::with_capacity(points.len());
        let mut nearest = Vec::with_capacity(points.len());
        for &point in points {
            check(deadline)?;
            let mut search = Search {
                point,
                triangles: &self.triangles,
                best: Hit {
                    squared: f64::INFINITY,
                    point,
                },
                remaining: &mut remaining,
                deadline,
            };
            if self.root.split.is_some() {
                self.root.visit(&mut search, &self.order, true)?;
            }
            self.root.visit(&mut search, &self.order, false)?;
            if !search.best.squared.is_finite() {
                return Err(Error::InvalidGeometry);
            }
            distances.push(search.best.squared.sqrt());
            nearest.push(search.best.point);
        }
        Ok((distances, nearest))
    }
}
