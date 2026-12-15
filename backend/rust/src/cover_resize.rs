//! Exact 2× studio reduction. The RGBA recipe premultiplies before
//! the separable Lanczos-3 filter, rounds after *each* axis, then restores
//! straight alpha before applying the shared float32 vignette. Combining
//! either rounding with a later stage changes transparent edges.

use crate::cover::{MAX_HEIGHT, MAX_WIDTH};

pub type Pixel = [u8; 4];
const ONE: i32 = 1 << 22;

struct Filter {
    start: usize,
    len: usize,
    taps: [i32; 12],
}

// The half-pixel phase is fixed at 2×. Every interior output sees
// twelve symmetric taps. At an edge, clip and renormalize them.
fn filters(half: usize) -> Vec<Filter> {
    let sinc = |x: f64| {
        let t = std::f64::consts::PI * x;
        t.sin() / t
    };
    (0..half)
        .map(|p| {
            let start = (p * 2).saturating_sub(5);
            let len = (p * 2 + 7).min(half * 2) - start;
            let mut f = [0.0; 12];
            for (i, w) in f[..len].iter_mut().enumerate() {
                let x = (start + i) as f64 * 0.5 - p as f64 - 0.25;
                *w = sinc(x) * sinc(x / 3.0);
            }
            let total: f64 = f.iter().sum();
            Filter {
                start,
                len,
                taps: f.map(|v| (v / total * f64::from(ONE)).round() as i32),
            }
        })
        .collect()
}

#[inline]
fn clamp(t: i32) -> u8 {
    ((t + (ONE >> 1)) >> 22).clamp(0, 255) as u8
}

#[inline]
fn premultiply([r, g, b, a]: Pixel) -> Pixel {
    match a {
        0 => [0; 4],
        255 => [r, g, b, a],
        _ => {
            let c = |v: u8| ((u16::from(v) * u16::from(a) + 127) / 255) as u8;
            [c(r), c(g), c(b), a]
        }
    }
}

#[inline]
fn restore([r, g, b, a]: Pixel) -> Pixel {
    if a == 0 || a == 255 {
        return [r, g, b, a];
    }
    let c = |v: u8| (u16::from(v) * 255 / u16::from(a)).min(255) as u8;
    [c(r), c(g), c(b), a]
}

#[inline(always)]
fn horizontal(pixels: &[Pixel], f: &Filter) -> Pixel {
    let mut acc = [0; 4];
    if f.len == 12 {
        let window = &pixels[f.start..f.start + 12];
        for i in 0..6 {
            for c in 0..4 {
                acc[c] += f.taps[i] * (i32::from(window[i][c]) + i32::from(window[11 - i][c]));
            }
        }
    } else {
        for (px, &w) in pixels[f.start..f.start + f.len].iter().zip(&f.taps) {
            for c in 0..4 {
                acc[c] += w * i32::from(px[c]);
            }
        }
    }
    acc.map(clamp)
}

#[inline(always)]
fn run(src: &[Pixel], w: usize, h: usize, brightness: &[f32], out: &mut [Pixel]) {
    let fx = filters(w);
    let mut plane = vec![[0; 4]; w * h * 2];
    let mut line = vec![[0; 4]; w * 2];
    for (input, temp) in src.chunks_exact(2 * w).zip(plane.chunks_exact_mut(w)) {
        if input.iter().all(|p| p[3] == 0) {
            continue;
        }
        for (px, &color) in line.iter_mut().zip(input) {
            *px = premultiply(color);
        }
        for (pixel, kernel) in temp.iter_mut().zip(&fx) {
            *pixel = horizontal(&line, kernel);
        }
    }
    let mut accum = vec![[0i32; 4]; w];
    for ((target, filter), weights) in out
        .chunks_exact_mut(w)
        .zip(filters(h))
        .zip(brightness.chunks_exact(w))
    {
        accum.fill([0; 4]);
        for (row, &weight) in plane[filter.start * w..(filter.start + filter.len) * w]
            .chunks_exact(w)
            .zip(&filter.taps)
        {
            for (p, v) in accum.iter_mut().zip(row) {
                for c in 0..4 {
                    p[c] += weight * i32::from(v[c]);
                }
            }
        }
        for ((px, v), &weight) in target.iter_mut().zip(&accum).zip(weights) {
            let [r, g, b, a] = restore(v.map(clamp));
            let shade = |v: u8| (f32::from(v) * weight) as u8;
            *px = [shade(r), shade(g), shade(b), a];
        }
    }
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
fn avx2(src: &[Pixel], w: usize, h: usize, brightness: &[f32], out: &mut [Pixel]) {
    run(src, w, h, brightness, out)
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "sse4.1")]
fn sse41(src: &[Pixel], w: usize, h: usize, brightness: &[f32], out: &mut [Pixel]) {
    run(src, w, h, brightness, out)
}

pub fn supported(width: usize, height: usize) -> bool {
    (1..=MAX_WIDTH / 2).contains(&width)
        && (1..=MAX_HEIGHT / 2).contains(&height)
        && height <= 2 * width
}

/// Return the final straight RGBA pixels for a validated 2× input.
pub fn finish(src: &[Pixel], w: usize, h: usize, brightness: &[f32]) -> Option<Vec<Pixel>> {
    if !supported(w, h)
        || src.len() != 4 * w * h
        || brightness.len() != w * h
        || brightness.iter().any(|v| !(0.0..=1.0).contains(v))
    {
        return None;
    }
    let mut out = vec![[0; 4]; w * h];
    #[cfg(target_arch = "x86_64")]
    if std::is_x86_feature_detected!("avx2") {
        // SAFETY: detection checks CPU and operating system support.
        unsafe { avx2(src, w, h, brightness, &mut out) };
        return Some(out);
    } else if std::is_x86_feature_detected!("sse4.1") {
        // SAFETY: older x86 hosts can still vectorize the integer products.
        // This kernel requires only the independently checked SSE4.1.
        unsafe { sse41(src, w, h, brightness, &mut out) };
        return Some(out);
    }
    run(src, w, h, brightness, &mut out);
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn host_dispatch_preserves_the_portable_filter() {
        for (w, h) in [(1, 1), (3, 5), (21, 13), (640, 480)] {
            let src: Vec<Pixel> = (0..4 * w * h)
                .map(|p| {
                    let v = p as u8;
                    [
                        v,
                        255 - v,
                        v.wrapping_mul(17),
                        [0, 1, 71, 128, 254, 255][p % 6],
                    ]
                })
                .collect();
            let weights = vec![0.86; w * h];
            let mut portable = vec![[0; 4]; w * h];
            run(&src, w, h, &weights, &mut portable);
            let host = finish(&src, w, h, &weights).unwrap();
            assert_eq!(portable, host);
            #[cfg(target_arch = "x86_64")]
            if std::is_x86_feature_detected!("sse4.1") {
                let mut legacy = vec![[0; 4]; w * h];
                // SAFETY: also exercise this path on AVX2-capable builders.
                unsafe { sse41(&src, w, h, &weights, &mut legacy) };
                assert_eq!(portable, legacy);
            }
        }
    }

    #[test]
    fn refuses_unsupported_inputs_before_filtering() {
        let src = [[20; 4]; 4];
        assert!(finish(&src, usize::MAX, 1, &[1.0]).is_none());
        assert!(finish(&src, 1, 0, &[]).is_none());
        assert!(finish(&src[..3], 1, 1, &[0.9]).is_none());
        assert!(finish(&src, 1, 1, &[]).is_none());
        for v in [f32::NAN, -0.01, 1.1] {
            assert!(finish(&src, 1, 1, &[v]).is_none());
        }
    }
}
