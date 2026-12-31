//! Studio cover rasterization for one visible face chunk. The ordered
//! scanline and fragment math is shared with the portable-shader adapter.

use std::collections::HashSet;

use crate::cover_normals::{Shader, interpolate};
use crate::cover_spans::{clipped, fragments, scanline, triangle_key};

pub const MAX_FACES: usize = 64_000;
pub const MAX_WIDTH: usize = 1280;
pub const MAX_HEIGHT: usize = 960;
// The same maximum hit storage as a portable pixel batch. Stream candidate
// rows directly instead of materializing a span table or a prefix sum.
const MAX_WINNERS: usize = 125_000;

#[derive(Clone, Copy)]
struct Hit {
    pixel: u32,
    face: u32,
    weights: [f64; 3],
}

struct Winners<'a> {
    slots: &'a mut [u32],
    hits: Vec<Hit>,
    limit: usize,
    batches: usize,
}

impl<'a> Winners<'a> {
    fn new(slots: &'a mut [u32], limit: usize) -> Self {
        Self {
            slots,
            hits: Vec::with_capacity(limit),
            limit,
            batches: 0,
        }
    }

    fn flush(&mut self, paint: &mut impl FnMut(&[Hit])) {
        if self.hits.is_empty() {
            return;
        }
        self.batches += 1;
        paint(&self.hits);
        for hit in self.hits.drain(..) {
            self.slots[hit.pixel as usize] = 0;
        }
    }

    fn replace(&mut self, hit: Hit, paint: &mut impl FnMut(&[Hit])) {
        let pixel = hit.pixel as usize;
        let slot = self.slots[pixel];
        if slot != 0 {
            self.hits[slot as usize - 1] = hit;
            return;
        }
        if self.hits.len() == self.limit {
            self.flush(paint);
        }
        self.hits.push(hit);
        self.slots[pixel] = self.hits.len() as u32;
    }
}

/// Keep precisely the first occurrence of every bitwise-identical triangle.
/// Depth is updated immediately in input order. Since the verified shader
/// uses only the winning normal, hidden updates need never be shaded.
pub fn draw(
    triangles: &[[[f32; 3]; 3]],
    normals: &[[[f64; 3]; 3]],
    width: usize,
    depth: &mut [f64],
    image: &mut [[u8; 3]],
    shader: Shader,
) -> Option<(u64, usize)> {
    if !(1..=MAX_FACES).contains(&triangles.len())
        || normals.len() != triangles.len()
        || !(1..=MAX_WIDTH).contains(&width)
        || depth.len() != image.len()
        || !depth.len().is_multiple_of(width)
        || !(1..=MAX_HEIGHT).contains(&(depth.len() / width))
        || triangles
            .iter()
            .flatten()
            .flatten()
            .any(|v| !(v.is_finite() && v.abs() <= i32::MAX as f32))
    {
        return None;
    }
    let height = depth.len() / width;
    let mut slots = vec![0; depth.len()];
    let mut winners = Winners::new(&mut slots, MAX_WINNERS.min(depth.len()));
    let mut paint = |hits: &[Hit]| {
        shader.paint(
            image,
            hits.iter().map(|hit| {
                let unit = interpolate(hit.weights, &normals[hit.face as usize]);
                (hit.pixel as usize, unit)
            }),
        );
    };
    let mut seen = HashSet::with_capacity(triangles.len());
    let mut candidates = 0u64;
    for (face, &triangle) in triangles.iter().enumerate() {
        let Some((denominator, [x0, x1, y0, y1])) = clipped(triangle, width, height) else {
            continue;
        };
        if !seen.insert(triangle_key(&triangles[face])) {
            continue;
        }
        for y in y0..=y1 {
            let span = scanline(triangle, x0, x1, y, face as u32);
            candidates += u64::from(span.count);
            fragments(triangle, denominator, span).for_each(|(x, z, weights)| {
                let pixel = y as usize * width + x as usize;
                if z < depth[pixel] {
                    depth[pixel] = z;
                    winners.replace(
                        Hit {
                            pixel: pixel as u32,
                            face: face as u32,
                            weights,
                        },
                        &mut paint,
                    );
                }
            });
        }
    }
    winners.flush(&mut paint);
    Some((candidates, winners.batches))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn flushes_only_when_a_new_winner_needs_space() {
        let mut slots = [0; 4];
        let mut buffer = Winners::new(&mut slots, 2);
        let mut order = Vec::new();
        let mut emit = |hits: &[Hit]| {
            assert_eq!(hits.len(), 2);
            order.extend(hits.iter().map(|hit| (hit.pixel, hit.face)));
        };
        for (face, pixel) in [0, 1, 0, 1, 2, 3].into_iter().enumerate() {
            buffer.replace(
                Hit {
                    pixel,
                    face: face as u32,
                    weights: [0.0; 3],
                },
                &mut emit,
            );
        }
        buffer.flush(&mut emit);
        assert_eq!(buffer.batches, 2);
        assert_eq!(order, [(0, 2), (1, 3), (2, 4), (3, 5)]);
        assert_eq!(slots, [0; 4]);
    }
}
