//! Depth for the small orthographic views used in similarity fingerprints.
//! Stream each triangle's scanlines into a bounded frame. No candidate pixels
//! or normals for hidden faces need to cross the Python boundary.

use crate::cover_spans::{fragments, scanline};
use std::collections::HashSet;

pub const MAX_FACES: usize = 64_000;
pub const MAX_SIDE: usize = 256;
type Triangle = [[f32; 3]; 3];

#[derive(Debug)]
pub struct InvalidView;

pub struct Hits {
    pub front_count: usize,
    pub indices: Vec<[u32; 2]>,
    pub samples: Vec<[f64; 4]>,
}

fn front([a, b, c]: Triangle, handedness: f32) -> bool {
    let edge = |p: [f32; 3]| [p[0] - a[0], p[1] - a[1], p[2] - a[2]];
    let ([x, y, z], [u, v, w]) = (edge(b), edge(c));
    let nz = x * v - y * u;
    if nz * handedness >= 0.0 {
        return false;
    }
    let nx = y * w - z * v;
    let ny = z * u - x * w;
    ((nx * nx + ny * ny) + nz * nz).sqrt() > 1e-8
}

fn bounds([a, b, c]: [f32; 3], side: usize) -> (i32, i32) {
    let last = side as i32 - 1;
    (
        (a.min(b).min(c).floor() as i32).clamp(0, last),
        (a.max(b).max(c).ceil() as i32).clamp(0, last),
    )
}

/// Resolve one chunk in input order. A front face can cover no pixel at
/// this resolution, but still prevents the all-back-facing silhouette.
pub fn depth(
    view: &[Triangle],
    screen: &[Triangle],
    handedness: f32,
    width: usize,
    height: usize,
) -> Result<Hits, InvalidView> {
    if !(1..=MAX_FACES).contains(&view.len())
        || view.len() != screen.len()
        || !handedness.is_finite()
        || handedness == 0.0
        || !(1..=MAX_SIDE).contains(&width)
        || !(1..=MAX_SIDE).contains(&height)
        || view
            .iter()
            .chain(screen)
            .flatten()
            .flatten()
            .any(|x| !x.is_finite())
    {
        return Err(InvalidView);
    }
    let mut front_count = 0;
    let mut seen = HashSet::new();
    let mut frame = vec![(f64::INFINITY, 0u32, [0.0; 3]); width * height];
    for (face, (&camera, &triangle)) in view.iter().zip(screen).enumerate() {
        if !front(camera, handedness) {
            continue;
        }
        front_count += 1;
        let [a, b, c] = triangle;
        let denominator = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1]);
        if denominator.abs() <= 1e-9 {
            continue;
        }
        let (x0, x1) = bounds([a[0], b[0], c[0]], width);
        let (y0, y1) = bounds([a[1], b[1], c[1]], height);
        // Repeated large triangles would visit the entire view over and over.
        // On tiny triangles a few depth tests cost less than a hash table entry.
        if (x1 - x0 + 1) * (y1 - y0 + 1) > 64 && !seen.insert(triangle.map(|p| p.map(f32::to_bits)))
        {
            continue;
        }
        for y in y0..=y1 {
            let span = scanline(triangle, x0, x1, y, face as u32);
            for (x, z, weights) in fragments(triangle, denominator, span) {
                let hit = &mut frame[y as usize * width + x as usize];
                if z < hit.0 {
                    *hit = (z, face as u32, weights);
                }
            }
        }
    }

    let count = frame.iter().filter(|hit| hit.0.is_finite()).count();
    let mut indices = Vec::with_capacity(count);
    let mut samples = Vec::with_capacity(count);
    for (pixel, (z, face, [w0, w1, w2])) in frame.into_iter().enumerate() {
        if z.is_finite() {
            indices.push([pixel as u32, face]);
            samples.push([z, w0, w1, w2]);
        }
    }
    Ok(Hits {
        front_count,
        indices,
        samples,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_depth_ties_and_subpixel_visibility() {
        let triangle = |size, z| [[0.0, 0.0, z], [0.0, size, z], [size, 0.0, z]];
        let tiny = [triangle(0.01, 0.0)];
        let hits = depth(&tiny, &tiny, 1.0, 16, 16).unwrap();
        assert_eq!(hits.front_count, 1);
        assert!(hits.indices.is_empty());
        let faces = [
            triangle(12.0, 2.0),
            triangle(12.0, 1.0),
            triangle(12.0, 1.0),
        ];
        let hits = depth(&faces, &faces, 1.0, 16, 16).unwrap();
        assert_eq!(hits.front_count, 3);
        assert_eq!(hits.indices.len(), 78);
        assert!(hits.indices.iter().all(|row| row[1] == 1));
        assert_eq!(hits.indices.len(), hits.samples.len());
        assert_eq!(depth(&faces, &faces, -1.0, 16, 16).unwrap().front_count, 0);
    }
}
