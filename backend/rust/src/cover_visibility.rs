//! Resolve visibility for an entire STL cover while visiting spans in face order.
use std::{mem::MaybeUninit, slice};

fn span(triangle: &[[f32; 3]; 3], x0: i32, x1: i32, center: f64) -> Option<(usize, usize)> {
    let mut low = f64::INFINITY;
    let mut high = f64::NEG_INFINITY;
    for (a, b) in [(0, 1), (1, 2), (2, 0)] {
        let [ax, ay, _] = triangle[a];
        let [bx, by, _] = triangle[b];
        let rise = f64::from(by - ay);
        if rise != 0.0 {
            let t = (center - f64::from(ay)) / rise;
            if (0.0..=1.0).contains(&t) {
                let x = f64::from(ax) + t * f64::from(bx - ax);
                low = low.min(x);
                high = high.max(x);
            }
        } else if f64::from(ay) == center {
            low = low.min(f64::from(ax.min(bx)));
            high = high.max(f64::from(ax.max(bx)));
        }
    }
    if !low.is_finite() {
        return None;
    }
    let left = ((low - 0.5).ceil() as i32 - 1).max(x0);
    let right = ((high - 0.5).floor() as i32 + 1).min(x1);
    if right < left {
        return None;
    }
    Some((left as usize, right as usize))
}

/// # Safety
/// All buffers must be aligned, non-overlapping and have the declared lengths.
/// Bounds must be clipped to the image and face indices must fit in i32.
/// Winner indices start at -1. Only weights with a winning face are initialized.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_cover_visibility(
    triangles: *const [[f32; 3]; 3],
    bounds: *const [i32; 4],
    denominators: *const f32,
    faces: usize,
    width: usize,
    pixel_count: usize,
    depth: *mut f64,
    winners: *mut i32,
    weights: *mut MaybeUninit<[f64; 3]>,
) -> usize {
    let triangles = unsafe { slice::from_raw_parts(triangles, faces) };
    let bounds = unsafe { slice::from_raw_parts(bounds, faces) };
    let denominators = unsafe { slice::from_raw_parts(denominators, faces) };
    let depth = unsafe { slice::from_raw_parts_mut(depth, pixel_count) };
    let winners = unsafe { slice::from_raw_parts_mut(winners, pixel_count) };
    let weights = unsafe { slice::from_raw_parts_mut(weights, pixel_count) };

    let mut candidates = 0;
    for (face, ((triangle, &[x0, x1, y0, y1]), &denominator)) in
        triangles.iter().zip(bounds).zip(denominators).enumerate()
    {
        let [[ax, ay, az], [bx, by, bz], [cx, cy, cz]] = *triangle;
        let dx0 = f64::from(by - cy);
        let dy0 = f64::from(cx - bx);
        let dx1 = f64::from(cy - ay);
        let dy1 = f64::from(ax - cx);
        let denomin = f64::from(denominator);
        let [az, bz, cz] = [az, bz, cz].map(f64::from);
        let [cx, cy] = [cx, cy].map(f64::from);

        for y in y0..=y1 {
            let center = f64::from(y) + 0.5;
            let Some((left, right)) = span(triangle, x0, x1, center) else {
                continue;
            };
            candidates += right - left + 1;
            let row = y as usize * width;
            let delta_y = center - cy;
            let dy0_delta = dy0 * delta_y;
            let dy1_delta = dy1 * delta_y;
            for x in left..=right {
                let delta_x = x as f64 + 0.5 - cx;
                let w0 = (dx0 * delta_x + dy0_delta) / denomin;
                let w1 = (dx1 * delta_x + dy1_delta) / denomin;
                let w2 = (1.0 - w0) - w1;
                if w0 >= 0.0 && w1 >= 0.0 && w2 >= 0.0 {
                    let z = (w0 * az + w1 * bz) + w2 * cz;
                    let pixel = row + x;
                    if z < depth[pixel] {
                        depth[pixel] = z;
                        winners[pixel] = face as i32;
                        weights[pixel].write([w0, w1, w2]);
                    }
                }
            }
        }
    }
    candidates
}
