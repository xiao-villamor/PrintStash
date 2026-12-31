//! Bounded depth-only raster for STL streaming covers.

use crate::{
    cover::{MAX_HEIGHT, MAX_WIDTH},
    cover_spans::{Span, clipped, fragments},
};

pub const MAX_FACES: usize = crate::binary_stl::MAX_BLOCK_FACES;
const MAX_BATCH: usize = 125_000;
const MAX_CANDIDATES: usize = 20_000_000;
struct Footprint {
    triangle: [[f32; 3]; 3],
    denominator: f32,
    bounds: [i32; 4],
    area: usize,
}

/// Screen-space depth across every chunk of a large STL. Only the resolved
/// depth is used for lighting. No colors or vertex normals cross this boundary.
pub struct Frame {
    width: usize,
    height: usize,
    batch: usize,
    depth: Vec<f64>,
    touched: Vec<u32>,
}

impl Frame {
    pub fn new(width: usize, height: usize, batch: usize) -> Option<Self> {
        if !(1..=MAX_WIDTH).contains(&width)
            || !(1..=MAX_HEIGHT).contains(&height)
            || !(1..=MAX_BATCH).contains(&batch)
        {
            return None;
        }
        Some(Self {
            width,
            height,
            batch,
            depth: vec![f64::INFINITY; width * height],
            touched: Vec::with_capacity(batch),
        })
    }

    pub fn shape(&self) -> [usize; 2] {
        [self.height, self.width]
    }

    pub fn pixels(&self) -> Vec<f32> {
        self.depth.iter().map(|&z| z as f32).collect()
    }

    /// The reference picks winners in float64, then writes a float32 depth
    /// buffer at each pixel-batch boundary. Preserve that rounding exactly.
    fn commit(&mut self) {
        for pixel in self.touched.drain(..) {
            let z = &mut self.depth[pixel as usize];
            *z = f64::from(*z as f32);
        }
    }

    /// The caller rotates the source in float64 using the same BLAS as the
    /// studio camera. Finish projection, face filtering and depth in one pass
    /// over that view. No screen or normal arrays are returned to Python.
    pub fn draw(
        &mut self,
        view: &[[[f64; 3]; 3]],
        middle: [f64; 2],
        scale: f64,
        remaining: usize,
    ) -> Option<(usize, bool)> {
        if !(1..=MAX_FACES).contains(&view.len())
            || remaining > MAX_CANDIDATES
            || !scale.is_finite()
            || scale <= 0.0
        {
            return None;
        }
        let mut boxes = Vec::with_capacity(view.len());
        let mut total = 0;
        let mut has_faces = false;
        for &[a, b, c] in view {
            let triangle = [a, b, c].map(|[x, y, z]| {
                [
                    ((x - middle[0]) * scale + self.width as f64 * 0.5) as f32,
                    (self.height as f64 * 0.5 - (y - middle[1]) * scale) as f32,
                    (z * scale) as f32,
                ]
            });
            // The portable worker rejects non-finite projections even on
            // degenerate source faces. Let it own that error classification.
            if triangle
                .iter()
                .flatten()
                .any(|v| !v.is_finite() || v.abs() > i32::MAX as f32)
            {
                return None;
            }
            // Classify the source before float32 rounding on the screen.
            let [x, y, z] = [0, 1, 2].map(|k| b[k] - a[k]);
            let [u, v, w] = [0, 1, 2].map(|k| c[k] - a[k]);
            let [nx, ny, nz] = [y * w - z * v, z * u - x * w, x * v - y * u];
            let length = ((nx * nx + ny * ny) + nz * nz).sqrt();
            if !length.is_finite() || length <= 1e-12 {
                continue;
            }
            // Even a valid subpixel facet can require the second camera.
            has_faces = true;
            if let Some((denominator, [x0, x1, y0, y1])) =
                clipped(triangle, self.width, self.height)
            {
                let area = ((x1 - x0 + 1) * (y1 - y0 + 1)) as usize;
                total += area;
                if total > remaining {
                    return None;
                }
                boxes.push(Footprint {
                    triangle,
                    denominator,
                    bounds: [x0, x1, y0, y1],
                    area,
                });
            }
        }
        // Only mutate the frame if every face fits. Otherwise the portable
        // renderer chooses a centered partial tile from the unchanged depth.
        self.resolve(boxes);
        Some((total, has_faces))
    }

    fn resolve(&mut self, boxes: Vec<Footprint>) {
        let mut used = 0;
        for Footprint {
            triangle,
            denominator,
            bounds: [x0, x1, y0, y1],
            area,
        } in boxes
        {
            if used + area > self.batch {
                self.commit();
                used = 0;
            }
            // An oversized box occupies its own batches. Each of its pixels
            // occurs once, so it can be committed immediately without scratch.
            let isolated = area > self.batch;
            for y in y0..=y1 {
                let row = Span {
                    face: 0,
                    y: y as u32,
                    left: x0 as u32,
                    count: (x1 - x0 + 1) as u32,
                };
                fragments(triangle, denominator, row).for_each(|(x, z, _)| {
                    let pixel = y as usize * self.width + x as usize;
                    if z < self.depth[pixel] {
                        if isolated {
                            self.depth[pixel] = f64::from(z as f32);
                        } else {
                            self.depth[pixel] = z;
                            self.touched.push(pixel as u32);
                        }
                    }
                });
            }
            if !isolated {
                used += area;
            }
        }
        self.commit();
    }
}

#[cfg(feature = "prototypes")]
use std::slice;

#[cfg(feature = "prototypes")]
/// # Safety
/// The buffers have the given lengths. Each box holds (face, x, y, width,
/// count, offset) after the canonical candidate budget has admitted and clipped
/// it. Scratch begins at +infinity and touched has room for every pixel.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_depth_boxes(
    triangles: *const [[f32; 3]; 3],
    denominators: *const f32,
    faces: usize,
    boxes: *const [i64; 6],
    box_count: usize,
    screen_width: usize,
    pixels: usize,
    depth: *mut f32,
    scratch: *mut f64,
    touched: *mut u32,
) {
    let triangles = unsafe { slice::from_raw_parts(triangles, faces) };
    let denominators = unsafe { slice::from_raw_parts(denominators, faces) };
    let boxes = unsafe { slice::from_raw_parts(boxes, box_count) };
    let depth = unsafe { slice::from_raw_parts_mut(depth, pixels) };
    let scratch = unsafe { slice::from_raw_parts_mut(scratch, pixels) };
    let touched = unsafe { slice::from_raw_parts_mut(touched, pixels) };
    let mut next = 0;
    for &[face, x0, y0, width, count, offset] in boxes {
        let [[ax, ay, az], [bx, by, bz], [cx, cy, cz]] = triangles[face as usize];
        let denom = f64::from(denominators[face as usize]);
        let dx0 = f64::from(by - cy);
        let dy0 = f64::from(cx - bx);
        let dx1 = f64::from(cy - ay);
        let dy1 = f64::from(ax - cx);
        let end = offset + count;
        let mut i = offset;
        while i < end {
            let y = y0 + i / width;
            let col = i % width;
            let row_count = (width - col).min(end - i);
            let delta_y = y as f64 + 0.5 - f64::from(cy);
            for x in x0 + col..x0 + col + row_count {
                let delta_x = x as f64 + 0.5 - f64::from(cx);
                let w0 = (dx0 * delta_x + dy0 * delta_y) / denom;
                let w1 = (dx1 * delta_x + dy1 * delta_y) / denom;
                let w2 = (1.0 - w0) - w1;
                if w0 >= 0.0 && w1 >= 0.0 && w2 >= 0.0 {
                    let z = (w0 * f64::from(az) + w1 * f64::from(bz)) + w2 * f64::from(cz);
                    let index = y as usize * screen_width + x as usize;
                    if z < f64::from(depth[index]) && z < scratch[index] {
                        if scratch[index] == f64::INFINITY {
                            touched[next] = index as u32;
                            next += 1;
                        }
                        scratch[index] = z;
                    }
                }
            }
            i += row_count;
        }
    }
    for &pixel in &touched[..next] {
        let index = pixel as usize;
        depth[index] = scratch[index] as f32;
        scratch[index] = f64::INFINITY;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FACE: [[f64; 3]; 3] = [[-1.0, 1.0, 1.0], [1.0, 1.0, 1.0], [-1.0, -1.0, 1.0]];

    #[test]
    fn charges_repeated_boxes_but_skips_degenerate_projections() {
        let mut frame = Frame::new(2, 2, 3).unwrap();
        assert_eq!(
            frame.draw(&[FACE, [FACE[0]; 3], FACE], [0.0; 2], 1.0, 8),
            Some((8, true))
        );
        assert_eq!(frame.pixels(), [1.0, 1.0, 1.0, f32::INFINITY]);
    }

    #[test]
    fn rejects_a_partial_tile_before_touching_the_frame() {
        let mut frame = Frame::new(2, 2, 8).unwrap();
        assert_eq!(frame.draw(&[FACE, FACE], [0.0; 2], 1.0, 7), None);
        assert!(frame.pixels().iter().all(|z| z.is_infinite()));
    }

    #[test]
    fn rejects_nonfinite_projection_before_writing_a_mixed_chunk() {
        let mut frame = Frame::new(4, 4, 8).unwrap();
        let face = [[-1.0, 1.0, 0.0], [1.0, 1.0, 0.0], [-1.0, -1.0, 0.0]];
        assert_eq!(
            frame.draw(&[face, [[f64::MAX; 3]; 3]], [0.0; 2], 1.0, 9),
            None
        );
        assert!(frame.pixels().iter().all(|z| z.is_infinite()));
        assert_eq!(
            frame.draw(&[[face[0]; 3]], [0.0; 2], 1.0, 9),
            Some((0, false))
        );
        assert_eq!(frame.draw(&[face], [0.0; 2], 1.0, 9), Some((9, true)));
    }
}
