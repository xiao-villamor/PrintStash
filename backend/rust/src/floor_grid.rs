//! Candidate pixels for the studio floor grid.
//!
//! Mirrors `printstash_core.mesh.floor_grid.paint_floor_grid` operation by
//! operation, in the same IEEE types NumPy uses there (float32 screen axes and
//! edge fade, float64 floor coordinates). Only basic arithmetic and `fmod`
//! (both exactly specified) run here. `hypot` and `pow`, whose NumPy loops may
//! use vendor SIMD libraries, stay in Python on the compact output, so the
//! result is byte-identical on every CPU.
//!
//! A pixel is skipped only when the reference would provably leave it
//! unchanged: covered by the mesh, edge fade exactly zero, line coverage
//! exactly zero, or radial distance certainly at least one (fade zero).

/// Scalars derived in Python exactly as the reference derives them.
#[derive(Clone, Copy, Debug)]
pub struct GridFrame {
    pub origin: [f64; 2],
    pub right: [f64; 2],
    pub up: [f64; 2],
    /// Footprint centre and fade radius, widened exactly from their dtype.
    pub footprint_center: [f64; 2],
    pub radius: [f64; 2],
    pub cell: f64,
    /// `max(pixel[axis], 1e-6)`.
    pub pixel: [f64; 2],
}

/// Per-column and per-row inputs, evaluated in Python with the reference's
/// own expressions so NumPy's promotion rules (which depend on whether the
/// view centre and scale are Python or NumPy scalars) are reproduced exactly.
pub struct GridAxes<'a> {
    /// `screen_x` / `screen_y`, widened exactly to float64.
    pub screen_x: &'a [f64],
    pub screen_y: &'a [f64],
    /// `abs(columns / width - 0.5) * 2` and the row equivalent (float32).
    pub edge_x: &'a [f32],
    pub edge_y: &'a [f32],
}

/// Compact per-pixel inputs for the transcendental tail of the reference.
#[derive(Default, Debug, PartialEq)]
pub struct Candidates {
    pub index: Vec<u32>,
    pub radial_x: Vec<f64>,
    pub radial_y: Vec<f64>,
    pub edge_fade: Vec<f32>,
    pub lines: Vec<f64>,
}

#[inline]
fn clip_f32(value: f32) -> f32 {
    if value.is_nan() {
        value
    } else {
        value.clamp(0.0, 1.0)
    }
}

#[inline]
fn clip_f64(value: f64) -> f64 {
    if value.is_nan() {
        value
    } else {
        value.clamp(0.0, 1.0)
    }
}

/// NumPy `remainder` for float64 with a positive divisor.
#[inline]
fn remainder(dividend: f64, divisor: f64) -> f64 {
    let modulo = dividend % divisor;
    if modulo != 0.0 {
        if (divisor < 0.0) != (modulo < 0.0) {
            modulo + divisor
        } else {
            modulo
        }
    } else {
        0.0_f64.copysign(divisor)
    }
}

/// Return every pixel whose grid alpha the reference could make non-zero.
///
/// `alpha` is the framebuffer's alpha channel, row-major, `width * height`.
pub fn candidates(
    frame: &GridFrame,
    axes: &GridAxes<'_>,
    alpha: impl Fn(usize) -> u8,
) -> Candidates {
    let mut out = Candidates::default();
    let width = axes.screen_x.len();
    let half_cell = frame.cell * 0.5;
    for (y, (&screen_y, &edge_y)) in axes.screen_y.iter().zip(axes.edge_y).enumerate() {
        let rise = [screen_y * frame.up[0], screen_y * frame.up[1]];
        let base = y * width;
        for (x, (&sx, &edge_x)) in axes.screen_x.iter().zip(axes.edge_x).enumerate() {
            let pixel = base + x;
            if alpha(pixel) != 0 {
                continue;
            }
            // np.maximum on float32 rows/columns, then the float32 fade.
            let edge = if edge_x.is_nan() || edge_y.is_nan() {
                f32::NAN
            } else {
                edge_x.max(edge_y)
            };
            let edge_fade = clip_f32((0.99_f32 - edge) / 0.11_f32);
            if edge_fade == 0.0 {
                continue;
            }
            let point = [
                (frame.origin[0] + sx * frame.right[0]) + rise[0],
                (frame.origin[1] + sx * frame.right[1]) + rise[1],
            ];
            let radial_x = (point[0] - frame.footprint_center[0]) / frame.radius[0];
            let radial_y = (point[1] - frame.footprint_center[1]) / frame.radius[1];
            // hypot >= 1 makes the fade exactly zero; keep a margin far above
            // any rounding difference between this sum and a hypot result.
            if radial_x * radial_x + radial_y * radial_y >= 1.0 + 1e-6 {
                continue;
            }
            let mut lines = 0.0_f64;
            for (&coordinate, &pixel) in point.iter().zip(&frame.pixel) {
                let distance = (remainder(coordinate + half_cell, frame.cell) - half_cell).abs();
                let coverage = clip_f64(0.95 - distance / pixel);
                // np.maximum propagates NaN; f64::max would drop it.
                lines = if coverage.is_nan() || lines.is_nan() {
                    f64::NAN
                } else {
                    lines.max(coverage)
                };
            }
            if lines == 0.0 {
                continue;
            }
            out.index.push(pixel as u32);
            out.radial_x.push(radial_x);
            out.radial_y.push(radial_y);
            out.edge_fade.push(edge_fade);
            out.lines.push(lines);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn remainder_matches_numpy_sign_rules() {
        assert_eq!(remainder(7.0, 5.0), 2.0);
        assert_eq!(remainder(-7.0, 5.0), 3.0);
        assert_eq!(remainder(-10.0, 5.0).to_bits(), 0.0_f64.to_bits());
    }

    #[test]
    fn covered_and_edge_pixels_are_never_candidates() {
        let frame = GridFrame {
            origin: [0.0, 0.0],
            right: [1.0, 0.0],
            up: [0.0, 1.0],
            footprint_center: [0.0, 0.0],
            radius: [1000.0, 1000.0],
            cell: 1.0,
            pixel: [1.0, 1.0],
        };
        let screen: Vec<f64> = (0..200).map(|i| f64::from(i) - 99.5).collect();
        let edge: Vec<f32> = (0..200)
            .map(|i| ((i as f32 + 0.5) / 200.0 - 0.5).abs() * 2.0)
            .collect();
        let axes = GridAxes {
            screen_x: &screen,
            screen_y: &screen,
            edge_x: &edge,
            edge_y: &edge,
        };
        let all = candidates(&frame, &axes, |_| 0);
        assert!(!all.index.is_empty());
        // The outermost ring has edge >= 0.99 and therefore zero fade.
        assert!(all.index.iter().all(|&p| {
            let (x, y) = (p as usize % 200, p as usize / 200);
            x != 0 && x != 199 && y != 0 && y != 199
        }));
        assert!(candidates(&frame, &axes, |_| 255).index.is_empty());
    }
}
