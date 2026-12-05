//! Bounded candidate spans and depth resolution for the STL cover prototype.
use std::slice;

#[derive(Clone, Copy, Default)]
#[repr(C)]
pub struct Span {
    pub face: u32,
    pub y: u32,
    pub left: u32,
    pub count: u32,
}

/// # Safety
/// The buffers must contain `faces` triangles and bounding boxes and `rows`
/// writable spans. Coordinates and indices come from the clipped Python pass.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_cover_spans(
    triangles: *const [[f32; 3]; 3],
    bounds: *const [i32; 4],
    faces: usize,
    spans: *mut Span,
    rows: usize,
) -> usize {
    let triangles = unsafe { slice::from_raw_parts(triangles, faces) };
    let bounds = unsafe { slice::from_raw_parts(bounds, faces) };
    let spans = unsafe { slice::from_raw_parts_mut(spans, rows) };
    let mut next = 0;
    for (face, (triangle, &[x0, x1, y0, y1])) in triangles.iter().zip(bounds).enumerate() {
        let edges = [
            (triangle[0], triangle[1]),
            (triangle[1], triangle[2]),
            (triangle[2], triangle[0]),
        ];
        for y in y0..=y1 {
            let center = f64::from(y) + 0.5;
            let mut low = f64::INFINITY;
            let mut high = f64::NEG_INFINITY;
            for ([ax, ay, _], [bx, by, _]) in edges {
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
            let (left, count) = if low.is_finite() {
                let left = ((low - 0.5).ceil() as i32 - 1).max(x0);
                let right = ((high - 0.5).floor() as i32 + 1).min(x1);
                (left, (right - left + 1).max(0))
            } else {
                (x0, 0)
            };
            spans[next] = Span {
                face: face as u32,
                y: y as u32,
                left: left as u32,
                count: count as u32,
            };
            next += 1;
        }
    }
    next
}

/// # Safety
/// All buffers must have their declared lengths. `slots` starts at -1 and
/// `winners` and `weights` have room for min(candidate count, pixel count).
/// Spans originate from `stl_cover_spans` for these triangles and dimensions.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn stl_cover_depth(
    triangles: *const [[f32; 3]; 3],
    denominators: *const f32,
    faces: usize,
    spans: *const Span,
    rows: usize,
    width: usize,
    image_size: usize,
    depth: *mut f64,
    slots: *mut i32,
    winners: *mut [u32; 2],
    weights: *mut [f64; 3],
    capacity: usize,
) -> usize {
    let triangles = unsafe { slice::from_raw_parts(triangles, faces) };
    let denominators = unsafe { slice::from_raw_parts(denominators, faces) };
    let spans = unsafe { slice::from_raw_parts(spans, rows) };
    let depth = unsafe { slice::from_raw_parts_mut(depth, image_size) };
    let slots = unsafe { slice::from_raw_parts_mut(slots, image_size) };
    let winners = unsafe { slice::from_raw_parts_mut(winners, capacity) };
    let weights = unsafe { slice::from_raw_parts_mut(weights, capacity) };
    let mut next = 0;
    for &Span {
        face,
        y,
        left,
        count,
    } in spans.iter().filter(|span| span.count > 0)
    {
        let [[ax, ay, az], [bx, by, bz], [cx, cy, cz]] = triangles[face as usize];
        let dx0 = f64::from(by - cy);
        let dy0 = f64::from(cx - bx);
        let dx1 = f64::from(cy - ay);
        let dy1 = f64::from(ax - cx);
        let delta_y = f64::from(y) + 0.5 - f64::from(cy);
        let denom = f64::from(denominators[face as usize]);
        for x in left..left + count {
            let delta_x = f64::from(x) + 0.5 - f64::from(cx);
            let w0 = (dx0 * delta_x + dy0 * delta_y) / denom;
            let w1 = (dx1 * delta_x + dy1 * delta_y) / denom;
            let w2 = (1.0 - w0) - w1;
            if w0 >= 0.0 && w1 >= 0.0 && w2 >= 0.0 {
                let z = (w0 * f64::from(az) + w1 * f64::from(bz)) + w2 * f64::from(cz);
                let pixel = y as usize * width + x as usize;
                if z < depth[pixel] {
                    depth[pixel] = z;
                    let slot = if slots[pixel] < 0 {
                        slots[pixel] = next as i32;
                        next += 1;
                        next - 1
                    } else {
                        slots[pixel] as usize
                    };
                    winners[slot] = [pixel as u32, face];
                    weights[slot] = [w0, w1, w2];
                }
            }
        }
    }
    for &[pixel, _] in &winners[..next] {
        slots[pixel as usize] = -1;
    }
    next
}
