//! Bounded depth-only raster for STL streaming covers.
use std::slice;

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
