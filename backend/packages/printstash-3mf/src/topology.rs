//! Surface topology and signed integrals, as the reference evaluates them.
//!
//! One sorted edge list per surface answers everything: whether every edge
//! has exactly two faces (watertight), whether those faces traverse it in
//! opposite directions (consistent winding), and which faces are connected
//! through shared edges (components). Like `signed_mesh_integral`, each
//! component's integral is taken about its own origin, the first corner of its
//! first face, so a component far from the others keeps its local precision.
//!
//! The global weld reproduces `compose_scene` followed by trimesh's
//! `merge_vertices`: placed referenced vertices are grouped by their position
//! rounded half-to-even to 1e-8 mm, each group takes its first member's
//! position, and reflected placements reverse their faces.

use crate::contract::MAX_ANALYSIS_VERTICES;
use crate::control::{Charge, Control};
use crate::error::Result;
use crate::scene::{Scene, linear, reverses_orientation};

/// Bits of one vertex index inside an edge key.
const VERTEX_BITS: u32 = 24;
const _: () = assert!(MAX_ANALYSIS_VERTICES < (1 << VERTEX_BITS));
/// trimesh's `tol.merge` (1e-8) as a decimal scale.
pub const WELD_SCALE: f64 = 1e8;

/// Closed-surface facts of one indexed surface.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Closure {
    /// Some edge does not have exactly two faces.
    Open,
    /// Closed, but two faces traverse an edge in the same direction.
    Inconsistent,
    Closed,
}

/// Every directed edge as `(undirected key, forward, face)` packed in a u128,
/// sorted so the faces of one undirected edge are adjacent.
pub(crate) struct Edges<'c> {
    sorted: Vec<u128>,
    _charge: Charge<'c>,
}

impl<'c> Edges<'c> {
    pub fn new(triangles: &[[u32; 3]], control: &'c Control) -> Result<Self> {
        let count = triangles.len() * 3;
        let charge = control.charge_for::<u128>(count)?;
        let mut sorted = Vec::with_capacity(count);
        for (face, triangle) in triangles.iter().enumerate() {
            control.tick()?;
            for (a, b) in [
                (triangle[0], triangle[1]),
                (triangle[1], triangle[2]),
                (triangle[2], triangle[0]),
            ] {
                let (low, high) = (u128::from(a.min(b)), u128::from(a.max(b)));
                let forward = u128::from(a < b);
                let key = (low << VERTEX_BITS) | high;
                sorted.push((key << 33) | (forward << 32) | face as u128);
            }
        }
        control.check()?;
        sorted.sort_unstable();
        control.check()?;
        Ok(Self {
            sorted,
            _charge: charge,
        })
    }

    /// Runs of directed edges sharing one undirected edge.
    fn groups(&self) -> impl Iterator<Item = &[u128]> {
        self.sorted.chunk_by(|a, b| a >> 33 == b >> 33)
    }

    pub fn closure(&self) -> Closure {
        let mut consistent = true;
        for group in self.groups() {
            let [first, second] = group else {
                return Closure::Open;
            };
            let key = first >> 33;
            let degenerate = key >> VERTEX_BITS == key & ((1 << VERTEX_BITS) - 1);
            if !degenerate && (first >> 32) & 1 == (second >> 32) & 1 {
                consistent = false;
            }
        }
        if consistent {
            Closure::Closed
        } else {
            Closure::Inconsistent
        }
    }

    /// For every face, the first face of its component (faces joined by an
    /// edge with exactly two faces, trimesh's `face_adjacency`).
    pub fn component_roots(&self, faces: usize, control: &'c Control) -> Result<Roots<'c>> {
        let charge = control.charge_for::<u32>(faces)?;
        let mut parent: Vec<u32> = (0..faces as u32).collect();
        fn find(parent: &mut [u32], mut face: u32) -> u32 {
            while parent[face as usize] != face {
                let grand = parent[parent[face as usize] as usize];
                parent[face as usize] = grand;
                face = grand;
            }
            face
        }
        for group in self.groups() {
            control.tick()?;
            if let [first, second] = group {
                let a = find(&mut parent, *first as u32);
                let b = find(&mut parent, *second as u32);
                // The smaller face is always the root, so every root is its
                // component's first face.
                match a.cmp(&b) {
                    std::cmp::Ordering::Less => parent[b as usize] = a,
                    std::cmp::Ordering::Greater => parent[a as usize] = b,
                    std::cmp::Ordering::Equal => {}
                }
            }
        }
        for face in 0..faces as u32 {
            let root = find(&mut parent, face);
            parent[face as usize] = root;
        }
        Ok(Roots {
            first_face: parent,
            _charge: charge,
        })
    }
}

/// The first face of each face's component.
pub(crate) struct Roots<'c> {
    first_face: Vec<u32>,
    _charge: Charge<'c>,
}

#[cfg(test)]
impl Roots<'_> {
    pub fn components(&self) -> usize {
        self.first_face
            .iter()
            .enumerate()
            .filter(|&(face, &root)| face as u32 == root)
            .count()
    }
}

/// Neumaier-compensated summation.
#[derive(Default)]
pub(crate) struct Compensated {
    sum: f64,
    correction: f64,
}

impl Compensated {
    pub fn add(&mut self, value: f64) {
        let total = self.sum + value;
        if self.sum.abs() >= value.abs() {
            self.correction += (self.sum - total) + value;
        } else {
            self.correction += (value - total) + self.sum;
        }
        self.sum = total;
    }

    pub fn total(&self) -> f64 {
        self.sum + self.correction
    }
}

/// The signed volume integral of a closed surface, each component taken about
/// its own origin. `point` maps a vertex index to coordinates.
pub(crate) fn signed_integral(
    triangles: &[[u32; 3]],
    roots: &Roots<'_>,
    point: impl Fn(u32) -> [f64; 3],
    control: &Control,
) -> Result<f64> {
    let mut sum = Compensated::default();
    for (triangle, &root) in triangles.iter().zip(&roots.first_face) {
        control.tick()?;
        let origin = point(triangles[root as usize][0]);
        let [a, b, c] = triangle.map(|index| {
            let p = point(index);
            [p[0] - origin[0], p[1] - origin[1], p[2] - origin[2]]
        });
        let det = a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0]);
        sum.add(det / 6.0);
    }
    Ok(sum.total())
}

/// Each resource's vertices that some triangle references, numbered densely
/// in index order; `u32::MAX` marks an orphan.
pub(crate) struct Referenced<'c> {
    ranks: Vec<Vec<u32>>,
    counts: Vec<u32>,
    _charge: Charge<'c>,
}

pub(crate) const ORPHAN: u32 = u32::MAX;

impl<'c> Referenced<'c> {
    pub fn new(scene: &Scene, control: &'c Control) -> Result<Self> {
        let vertices = scene.resources().iter().map(|r| r.vertices().len()).sum();
        let charge = control.charge_for::<u32>(vertices)?;
        let mut ranks = Vec::with_capacity(scene.resources().len());
        let mut counts = Vec::with_capacity(scene.resources().len());
        for resource in scene.resources() {
            let mut rank = vec![ORPHAN; resource.vertices().len()];
            for &index in resource.triangles().iter().flatten() {
                control.tick()?;
                rank[index as usize] = 0;
            }
            let mut next = 0u32;
            for slot in rank.iter_mut().filter(|slot| **slot != ORPHAN) {
                *slot = next;
                next += 1;
            }
            ranks.push(rank);
            counts.push(next);
        }
        Ok(Self {
            ranks,
            counts,
            _charge: charge,
        })
    }

    /// Dense rank of each vertex of resource `at`, or [`ORPHAN`].
    pub fn ranks(&self, at: usize) -> &[u32] {
        &self.ranks[at]
    }

    pub fn count(&self, at: usize) -> usize {
        self.counts[at] as usize
    }
}

/// The placed scene after global welding: one position per welded vertex and
/// every placed face, reflected placements reversed.
pub(crate) struct Welded<'c> {
    pub positions: Vec<[f64; 3]>,
    pub triangles: Vec<[u32; 3]>,
    _charges: [Charge<'c>; 2],
}

/// A placed coordinate is not finite, or its 1e-8 mm weld key overflows
/// i64, so the reference's weld has no meaningful answer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct OutOfRange;

fn weld_key(point: [f64; 3]) -> Option<[i64; 3]> {
    const LIMIT: f64 = 9_223_372_036_854_775_808.0; // 2^63
    let mut key = [0i64; 3];
    for (slot, value) in key.iter_mut().zip(point) {
        let scaled = (value * WELD_SCALE).round_ties_even();
        if !(-LIMIT..LIMIT).contains(&scaled) {
            return None;
        }
        *slot = scaled as i64;
    }
    Some(key)
}

fn place(transform: &crate::scene::Affine, [x, y, z]: [f64; 3]) -> [f64; 3] {
    [0, 1, 2].map(|axis| {
        let t = transform[axis];
        x * t[0] + y * t[1] + z * t[2] + t[3]
    })
}

/// Weld every placed referenced vertex of `scene`.
pub(crate) fn weld<'c>(
    scene: &Scene,
    referenced: &Referenced<'_>,
    control: &'c Control,
) -> Result<std::result::Result<Welded<'c>, OutOfRange>> {
    // Each instance's resource index and the global ordinal of its first
    // referenced vertex, in composed order.
    let mut placements = Vec::with_capacity(scene.transforms().len());
    let mut placed_count = 0usize;
    for (&resource, transform) in scene.instance_resources().iter().zip(scene.transforms()) {
        placements.push((resource as usize, transform, placed_count));
        placed_count += referenced.count(resource as usize);
    }
    let face_count = scene.triangle_count() as usize;

    // Keys sort with their ordinal, so each group's first entry is its first
    // occurrence, whose position the group keeps.
    let key_charge = control.charge_for::<([i64; 3], u32)>(placed_count)?;
    let mut keys: Vec<([i64; 3], u32)> = Vec::with_capacity(placed_count);
    for &(resource, transform, offset) in &placements {
        let ranks = referenced.ranks(resource);
        for (vertex, &rank) in scene.resources()[resource].vertices().iter().zip(ranks) {
            control.tick()?;
            let placed = place(transform, *vertex);
            // compose_scene places orphans too and refuses any non-finite one.
            if !placed.iter().all(|value| value.is_finite()) {
                return Ok(Err(OutOfRange));
            }
            if rank == ORPHAN {
                continue;
            }
            let Some(key) = weld_key(placed) else {
                return Ok(Err(OutOfRange));
            };
            keys.push((key, (offset + rank as usize) as u32));
        }
    }
    control.check()?;
    keys.sort_unstable();
    control.check()?;

    // Welded ids follow key order; only each group's leader matters.
    let remap_charge = control.charge_for::<u32>(placed_count)?;
    let mut remap = vec![0u32; placed_count];
    let mut leaders: Vec<(u32, u32)> = Vec::new();
    for group in keys.chunk_by(|a, b| a.0 == b.0) {
        control.tick()?;
        let welded = leaders.len() as u32;
        leaders.push((group[0].1, welded));
        for &(_, ordinal) in group {
            remap[ordinal as usize] = welded;
        }
    }
    drop(keys);
    drop(key_charge);
    // Leaders in ordinal order, so one more pass over the placements finds
    // each leader's position without storing every placed position.
    leaders.sort_unstable();

    let position_charge = control.charge_for::<[f64; 3]>(leaders.len())?;
    let mut positions = vec![[0.0; 3]; leaders.len()];
    let triangle_charge = control.charge_for::<[u32; 3]>(face_count)?;
    let mut triangles = Vec::with_capacity(face_count);
    let mut next = leaders.iter().peekable();
    for &(at, transform, offset) in &placements {
        let resource = &scene.resources()[at];
        let ranks = referenced.ranks(at);
        for (vertex, &rank) in resource.vertices().iter().zip(ranks) {
            if rank == ORPHAN {
                continue;
            }
            let ordinal = (offset + rank as usize) as u32;
            if let Some(&&(leader, welded)) = next.peek()
                && leader == ordinal
            {
                positions[welded as usize] = place(transform, *vertex);
                next.next();
            }
        }
        let reversed = reverses_orientation(&linear(transform));
        for triangle in resource.triangles() {
            control.tick()?;
            let [a, b, c] = triangle.map(|index| remap[offset + ranks[index as usize] as usize]);
            triangles.push(if reversed { [c, b, a] } else { [a, b, c] });
        }
    }
    drop(remap);
    drop(remap_charge);
    Ok(Ok(Welded {
        positions,
        triangles,
        _charges: [position_charge, triangle_charge],
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tetrahedron() -> (Vec<[f64; 3]>, Vec<[u32; 3]>) {
        (
            vec![
                [0.0, 0.0, 0.0],
                [10.0, 0.0, 0.0],
                [1.0, 20.0, 0.0],
                [2.0, 3.0, 30.0],
            ],
            vec![[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]],
        )
    }

    fn closure(triangles: &[[u32; 3]]) -> Closure {
        Edges::new(triangles, &Control::unlimited())
            .unwrap()
            .closure()
    }

    #[test]
    fn a_tetrahedron_is_closed_and_one_component() {
        let (_, triangles) = tetrahedron();
        let control = Control::unlimited();
        let edges = Edges::new(&triangles, &control).unwrap();
        assert_eq!(edges.closure(), Closure::Closed);
        assert_eq!(edges.component_roots(4, &control).unwrap().components(), 1);
    }

    #[test]
    fn a_missing_face_is_open_and_a_flipped_face_inconsistent() {
        let (_, mut triangles) = tetrahedron();
        triangles[0] = [0, 1, 2];
        assert_eq!(closure(&triangles), Closure::Inconsistent);
        triangles.pop();
        assert_eq!(closure(&triangles), Closure::Open);
    }

    #[test]
    fn faces_sharing_only_a_vertex_are_separate_components() {
        let (vertices, triangles) = tetrahedron();
        let mut joined = triangles.clone();
        // A second tetrahedron reusing vertex 3 as its own first vertex.
        let shift = vertices.len() as u32 - 1;
        joined.extend(
            triangles
                .iter()
                .map(|t| t.map(|i| if i == 0 { 3 } else { i + shift })),
        );
        let control = Control::unlimited();
        let edges = Edges::new(&joined, &control).unwrap();
        let roots = edges.component_roots(joined.len(), &control).unwrap();
        assert_eq!(roots.components(), 2);
        assert_eq!(roots.first_face[4..], [4, 4, 4, 4]);
    }

    #[test]
    fn component_origins_keep_a_far_component_precise() {
        let (vertices, triangles) = tetrahedron();
        let mut points = vertices.clone();
        points.extend(vertices.iter().map(|p| p.map(|v| v + 1e9)));
        let mut faces = triangles.clone();
        faces.extend(triangles.iter().map(|t| t.map(|i| i + 4)));
        let control = Control::unlimited();
        let edges = Edges::new(&faces, &control).unwrap();
        let roots = edges.component_roots(faces.len(), &control).unwrap();
        let value = signed_integral(&faces, &roots, |i| points[i as usize], &control).unwrap();
        assert!((value - 2000.0).abs() < 1e-9, "{value}");
    }

    #[test]
    fn weld_keys_round_half_to_even_and_refuse_overflow() {
        // Products 0.5, 2.5 and 12.5 are exact, so only the tie rule decides.
        assert_eq!(weld_key([0.5e-8, -2.5e-8, 1.25e-7]), Some([0, -2, 12]));
        assert_eq!(weld_key([1e11, 0.0, 0.0]), None);
    }

    #[test]
    fn compensated_sum_keeps_small_terms() {
        let mut sum = Compensated::default();
        for value in [1e16, 1.0, -1e16] {
            sum.add(value);
        }
        assert_eq!(sum.total(), 1.0);
    }
}
