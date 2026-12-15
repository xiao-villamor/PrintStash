//! Bounded candidate spans and depth resolution for full STL covers.
//!
//! Both passes validate what they are given and return [`InvalidInput`]
//! instead of indexing out of range, so a caller's mistake reaches Python as
//! a `ValueError` rather than a panic.

/// One candidate row of a face: `count` pixels from `left` on row `y`.
///
/// `repr(C)` because the Python adapter passes a `(rows, 4)` uint32 array.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(C)]
pub struct Span {
    pub face: u32,
    pub y: u32,
    pub left: u32,
    pub count: u32,
}

/// A buffer that does not describe the frame or the faces it claims to.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InvalidInput(pub &'static str);

impl std::fmt::Display for InvalidInput {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(self.0)
    }
}

/// Candidate spans of `triangles` inside their clipped `bounds`
/// (`[x0, x1, y0, y1]`, inclusive), one span per bounded row, in face order.
///
/// Returns the number of spans written. Every bound must be non-negative and
/// ordered, and `spans` must hold every bounded row.
pub fn spans(
    triangles: &[[[f32; 3]; 3]],
    bounds: &[[i32; 4]],
    spans: &mut [Span],
) -> Result<usize, InvalidInput> {
    if triangles.len() != bounds.len() || triangles.len() > u32::MAX as usize {
        return Err(InvalidInput("cover spans need one bound per face"));
    }
    let mut rows = 0_usize;
    for &[x0, x1, y0, y1] in bounds {
        if x0 < 0 || y0 < 0 || x1 < x0 || y1 < y0 {
            return Err(InvalidInput(
                "cover span bounds must be ordered and clipped",
            ));
        }
        rows += (y1 - y0) as usize + 1;
    }
    if rows > spans.len() {
        return Err(InvalidInput("cover span rows exceed the output"));
    }
    let mut next = 0;
    for (face, (triangle, &[x0, x1, y0, y1])) in triangles.iter().zip(bounds).enumerate() {
        for y in y0..=y1 {
            spans[next] = scanline(*triangle, x0, x1, y, face as u32);
            next += 1;
        }
    }
    Ok(next)
}

/// Compare the exact projected words, including signed zeros. Hash a flat
/// row and retain only a reference to the immutable batch in the set.
pub(crate) fn triangle_key(triangle: &[[f32; 3]; 3]) -> &[u32; 9] {
    bytemuck::cast_ref(triangle)
}

fn bounds([a, b, c]: [f32; 3], side: usize) -> (i32, i32) {
    let last = side as i32 - 1;
    (
        (a.min(b).min(c).floor() as i32).clamp(0, last),
        (a.max(b).max(c).ceil() as i32).clamp(0, last),
    )
}

/// Shared float32 degeneracy threshold and inclusive screen bounds.
pub(crate) fn clipped(
    triangle: [[f32; 3]; 3],
    width: usize,
    height: usize,
) -> Option<(f32, [i32; 4])> {
    let [a, b, c] = triangle;
    let denominator = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1]);
    if denominator.abs() <= 1e-9 {
        return None;
    }
    let (x0, x1) = bounds([a[0], b[0], c[0]], width);
    let (y0, y1) = bounds([a[1], b[1], c[1]], height);
    Some((denominator, [x0, x1, y0, y1]))
}

/// Use the same half-pixel guard for materialized cover spans and streamed
/// descriptor rows. The barycentric test below decides actual coverage.
#[inline]
pub(crate) fn scanline([a, b, c]: [[f32; 3]; 3], x0: i32, x1: i32, y: i32, face: u32) -> Span {
    let edges = [(a, b), (b, c), (c, a)];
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
        let left = ((low - 0.5).ceil() as i32).saturating_sub(1).max(x0);
        let right = ((high - 0.5).floor() as i32).saturating_add(1).min(x1);
        (left, right.saturating_sub(left).saturating_add(1).max(0))
    } else {
        (x0, 0)
    };
    Span {
        face,
        y: y as u32,
        left: left as u32,
        count: count as u32,
    }
}

/// The per-pixel depth state one block updates.
///
/// `depth` and `slots` cover the whole row-major frame; `slots` is -1
/// everywhere between calls. `winners` and `weights` hold this call's hits.
pub struct DepthTarget<'a> {
    pub width: usize,
    pub depth: &'a mut [f64],
    pub slots: &'a mut [i32],
    pub winners: &'a mut [[u32; 2]],
    pub weights: &'a mut [[f64; 3]],
}

/// Resolve the nearest face of every candidate pixel in `spans`.
///
/// Writes one `(pixel, face)` winner and its barycentric weights per pixel
/// whose depth improved, returns how many, and leaves `slots` at -1 again.
/// Every span must lie inside the frame and name one of `triangles`.
pub fn depth(
    triangles: &[[[f32; 3]; 3]],
    denominators: &[f32],
    spans: &[Span],
    target: DepthTarget<'_>,
) -> Result<usize, InvalidInput> {
    let DepthTarget {
        width,
        depth,
        slots,
        winners,
        weights,
    } = target;
    if triangles.len() != denominators.len() {
        return Err(InvalidInput("cover depth needs one denominator per face"));
    }
    if width == 0
        || depth.len() != slots.len()
        || !depth.len().is_multiple_of(width)
        || depth.len() > i32::MAX as usize
        || winners.len() != weights.len()
    {
        return Err(InvalidInput(
            "cover depth buffers do not describe one frame",
        ));
    }
    let height = depth.len() / width;
    for span in spans.iter().filter(|span| span.count > 0) {
        let end = span.left as usize + span.count as usize;
        if span.face as usize >= triangles.len() || span.y as usize >= height || end > width {
            return Err(InvalidInput("cover span lies outside the frame or faces"));
        }
    }
    let mut next = 0;
    let outcome = resolve(
        triangles,
        denominators,
        spans,
        width,
        depth,
        slots,
        winners,
        weights,
        &mut next,
    );
    for &[pixel, _] in &winners[..next] {
        slots[pixel as usize] = -1;
    }
    outcome.map(|()| next)
}

#[allow(clippy::too_many_arguments)]
fn resolve(
    triangles: &[[[f32; 3]; 3]],
    denominators: &[f32],
    spans: &[Span],
    width: usize,
    depth: &mut [f64],
    slots: &mut [i32],
    winners: &mut [[u32; 2]],
    weights: &mut [[f64; 3]],
    next: &mut usize,
) -> Result<(), InvalidInput> {
    for &span in spans.iter().filter(|span| span.count > 0) {
        let Span { face, y, .. } = span;
        for (x, z, barycentric) in
            fragments(triangles[face as usize], denominators[face as usize], span)
        {
            let pixel = y as usize * width + x as usize;
            if z < depth[pixel] {
                let slot = if slots[pixel] < 0 {
                    if *next == winners.len() {
                        return Err(InvalidInput("cover depth hits exceed the capacity"));
                    }
                    slots[pixel] = *next as i32;
                    *next += 1;
                    *next - 1
                } else {
                    let slot = slots[pixel] as usize;
                    if slot >= *next {
                        return Err(InvalidInput("cover depth slots were not reset"));
                    }
                    slot
                };
                depth[pixel] = z;
                winners[slot] = [pixel as u32, face];
                weights[slot] = barycentric;
            }
        }
    }
    Ok(())
}

/// Subtract in float32 before promoting the pixel math to float64, exactly
/// as in the portable rasterizer. Both cameras resolve equal depths in order.
/// Prefer `for_each` for full rows. This fuses the consumer with the range
/// loop so the compiler need not search ahead for each successive hit.
#[inline]
pub(crate) fn fragments(
    triangle: [[f32; 3]; 3],
    denominator: f32,
    Span { y, left, count, .. }: Span,
) -> impl Iterator<Item = (u32, f64, [f64; 3])> {
    let [[ax, ay, az], [bx, by, bz], [cx, cy, cz]] = triangle;
    let dx0 = f64::from(by - cy);
    let dy0 = f64::from(cx - bx);
    let dx1 = f64::from(cy - ay);
    let dy1 = f64::from(ax - cx);
    let delta_y = f64::from(y) + 0.5 - f64::from(cy);
    let denom = f64::from(denominator);
    (left..left + count).filter_map(move |x| {
        let delta_x = f64::from(x) + 0.5 - f64::from(cx);
        let w0 = (dx0 * delta_x + dy0 * delta_y) / denom;
        let w1 = (dx1 * delta_x + dy1 * delta_y) / denom;
        let w2 = (1.0 - w0) - w1;
        if w0 >= 0.0 && w1 >= 0.0 && w2 >= 0.0 {
            let z = (w0 * f64::from(az) + w1 * f64::from(bz)) + w2 * f64::from(cz);
            Some((x, z, [w0, w1, w2]))
        } else {
            None
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_signed_zero_distinct_in_triangle_keys() {
        let duplicate = TRIANGLE;
        let mut signed = TRIANGLE;
        signed[0][0] = -0.0;
        assert_eq!(triangle_key(&TRIANGLE), triangle_key(&duplicate));
        assert_ne!(triangle_key(&TRIANGLE), triangle_key(&signed));
    }

    const TRIANGLE: [[f32; 3]; 3] = [[0.0, 0.0, 1.0], [2.0, 0.0, 1.0], [0.0, 2.0, 1.0]];

    fn denominator([a, b, c]: [[f32; 3]; 3]) -> f32 {
        (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
    }

    struct Frame {
        depth: Vec<f64>,
        slots: Vec<i32>,
        winners: Vec<[u32; 2]>,
        weights: Vec<[f64; 3]>,
    }

    impl Frame {
        fn new(pixels: usize, capacity: usize) -> Self {
            Self {
                depth: vec![f64::INFINITY; pixels],
                slots: vec![-1; pixels],
                winners: vec![[0; 2]; capacity],
                weights: vec![[0.0; 3]; capacity],
            }
        }

        fn target(&mut self, width: usize) -> DepthTarget<'_> {
            DepthTarget {
                width,
                depth: &mut self.depth,
                slots: &mut self.slots,
                winners: &mut self.winners,
                weights: &mut self.weights,
            }
        }
    }

    #[test]
    fn resolves_a_triangle_and_resets_its_slots() {
        let mut rows = [Span::default(); 2];
        assert_eq!(spans(&[TRIANGLE], &[[0, 1, 0, 1]], &mut rows), Ok(2));
        let mut frame = Frame::new(4, 4);
        let hits = depth(
            &[TRIANGLE],
            &[denominator(TRIANGLE)],
            &rows,
            frame.target(2),
        );
        assert_eq!(hits, Ok(3));
        assert_eq!(frame.slots, [-1; 4]);
        assert_eq!(&frame.winners[..3], &[[0, 0], [1, 0], [2, 0]]);
    }

    #[test]
    fn refuses_bounds_with_more_rows_than_the_output() {
        let mut rows = [Span::default(); 1];
        assert!(spans(&[TRIANGLE], &[[0, 1, 0, 1]], &mut rows).is_err());
    }

    #[test]
    fn refuses_unclipped_bounds() {
        let mut rows = [Span::default(); 4];
        assert!(spans(&[TRIANGLE], &[[-1, 1, 0, 1]], &mut rows).is_err());
        assert!(spans(&[TRIANGLE], &[[1, 0, 0, 1]], &mut rows).is_err());
        assert!(spans(&[TRIANGLE, TRIANGLE], &[[0, 1, 0, 1]], &mut rows).is_err());
    }

    #[test]
    fn refuses_a_span_outside_the_frame_or_faces() {
        let outside = [
            Span {
                face: 1,
                y: 0,
                left: 0,
                count: 1,
            },
            Span {
                face: 0,
                y: 2,
                left: 0,
                count: 1,
            },
            Span {
                face: 0,
                y: 0,
                left: 1,
                count: 2,
            },
            Span {
                face: 0,
                y: 0,
                left: u32::MAX,
                count: u32::MAX,
            },
        ];
        for span in outside {
            let mut frame = Frame::new(4, 4);
            let result = depth(
                &[TRIANGLE],
                &[denominator(TRIANGLE)],
                &[span],
                frame.target(2),
            );
            assert!(result.is_err(), "{span:?}");
            assert_eq!(frame.depth, [f64::INFINITY; 4], "{span:?}");
        }
    }

    #[test]
    fn refuses_hits_beyond_the_capacity_and_still_resets_slots() {
        let rows = [Span {
            face: 0,
            y: 0,
            left: 0,
            count: 2,
        }];
        let mut frame = Frame::new(4, 1);
        let result = depth(
            &[TRIANGLE],
            &[denominator(TRIANGLE)],
            &rows,
            frame.target(2),
        );
        assert!(result.is_err());
        assert_eq!(frame.slots, [-1; 4]);
    }

    #[test]
    fn refuses_stale_slots() {
        let rows = [Span {
            face: 0,
            y: 0,
            left: 0,
            count: 1,
        }];
        let mut frame = Frame::new(4, 4);
        frame.slots[0] = 3;
        let result = depth(
            &[TRIANGLE],
            &[denominator(TRIANGLE)],
            &rows,
            frame.target(2),
        );
        assert!(result.is_err());
    }

    #[test]
    fn refuses_buffers_that_are_not_one_frame() {
        let mut frame = Frame::new(5, 4);
        assert!(depth(&[TRIANGLE], &[denominator(TRIANGLE)], &[], frame.target(2)).is_err());
        let mut frame = Frame::new(4, 4);
        assert!(depth(&[TRIANGLE], &[], &[], frame.target(2)).is_err());
        assert!(depth(&[TRIANGLE], &[denominator(TRIANGLE)], &[], frame.target(0)).is_err());
    }
}
