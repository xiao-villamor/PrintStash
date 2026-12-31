//! Final per-call cover hits with unit shading normals.
//!
//! Replaces the NumPy tail of the STL cover callback after `stl_cover_depth`:
//! `argsort` of the (unique) target pixels, barycentric interpolation of the
//! corner normals and their normalisation. Every step is float64 IEEE
//! arithmetic in NumPy's operation order, so results are bit-identical:
//! `(w0*n0 + w1*n1) + w2*n2`, `sqrt((x*x + y*y) + z*z)` and division by the
//! length (by 1.0 when the length is zero).

/// The ordered NumPy output and direct studio shader share the exact
/// interpolation and normalization order, including zero-length normals.
// A call per winning pixel also makes the compiler pass the vector through
// memory. Keep the three components in the shader loop across codegen units.
#[inline(always)]
pub fn interpolate([w0, w1, w2]: [f64; 3], [n0, n1, n2]: &[[f64; 3]; 3]) -> [f64; 3] {
    let component = |axis: usize| (w0 * n0[axis] + w1 * n1[axis]) + w2 * n2[axis];
    let v = [component(0), component(1), component(2)];
    let length = ((v[0] * v[0] + v[1] * v[1]) + v[2] * v[2]).sqrt();
    let divisor = if length == 0.0 { 1.0 } else { length };
    [v[0] / divisor, v[1] / divisor, v[2] / divisor]
}

/// Sort the unique hits of one depth call and interpolate their normals.
///
/// `winners[i] = [pixel, face]` with distinct pixels; `weights[i]` are the
/// matching barycentric weights. `normals` holds three float64 corner normals
/// per face of the block. Returns pixels (ascending) and unit normals.
pub fn ordered_normals(
    winners: &[[u32; 2]],
    weights: &[[f64; 3]],
    normals: &[[[f64; 3]; 3]],
) -> (Vec<u32>, Vec<[f64; 3]>) {
    let mut order: Vec<u32> = (0..winners.len() as u32).collect();
    // Pixels are unique within a depth call, so this is NumPy's argsort order.
    order.sort_unstable_by_key(|&slot| winners[slot as usize][0]);
    let mut pixels = Vec::with_capacity(order.len());
    let mut shaded = Vec::with_capacity(order.len());
    for slot in order {
        let [pixel, face] = winners[slot as usize];
        pixels.push(pixel);
        shaded.push(interpolate(weights[slot as usize], &normals[face as usize]));
    }
    (pixels, shaded)
}

/// The studio preview shader (`make_preview_shade`) with its bound constants.
#[derive(Clone, Copy, Debug)]
pub struct Shader {
    pub key: [f64; 3],
    pub fill: [f64; 3],
    pub half: [f64; 3],
    pub key_colour: [f64; 3],
    pub fill_colour: [f64; 3],
    pub rim_colour: [f64; 3],
    pub body: [f64; 3],
    pub ambient: f64,
    pub key_strength: f64,
    pub fill_strength: f64,
    pub rim_strength: f64,
    pub rim_power: f64,
    pub specular_strength: f64,
    pub specular_power: f64,
    /// The rasteriser's float32 base colour, widened.
    pub base: [f64; 3],
}

/// NumPy `clip` for float64: NaN propagates, otherwise max then min.
#[inline]
fn clip(value: f64, low: f64, high: f64) -> f64 {
    if value.is_nan() {
        return value;
    }
    let raised = if value > low { value } else { low };
    if raised < high { raised } else { high }
}

/// `normal @ direction` as the dispatched OpenBLAS dgemv kernel rounds it.
/// Callers verify this against NumPy at load time before trusting it.
#[inline(always)]
fn dot(normal: [f64; 3], direction: [f64; 3]) -> f64 {
    normal[2].mul_add(
        direction[2],
        normal[0].mul_add(direction[0], normal[1] * direction[1]),
    )
}

impl Shader {
    /// Choose the CPU path once per batch. Inline the iterator and its
    /// interpolation into that loop on both portable and FMA targets.
    pub(crate) fn paint(
        &self,
        image: &mut [[u8; 3]],
        normals: impl Iterator<Item = (usize, [f64; 3])>,
    ) {
        #[cfg(target_arch = "x86_64")]
        if std::is_x86_feature_detected!("fma") {
            // SAFETY: this CPU supports FMA. Both paths use the same mul_add order.
            return unsafe { self.paint_fma(image, normals) };
        }
        self.paint_inner(image, normals)
    }

    #[cfg(target_arch = "x86_64")]
    #[target_feature(enable = "fma")]
    fn paint_fma(&self, image: &mut [[u8; 3]], normals: impl Iterator<Item = (usize, [f64; 3])>) {
        self.paint_inner(image, normals)
    }

    #[inline(always)]
    fn paint_inner(&self, image: &mut [[u8; 3]], normals: impl Iterator<Item = (usize, [f64; 3])>) {
        // Flat areas repeat across many adjacent triangles. Keep a bounded
        // table on the stack, scoped to this batch and light. Compare all
        // bits, including signed zeros. Collisions just recompute the shade.
        let mut recent = [None; 64];
        for (pixel, unit) in normals {
            let key = unit.map(f64::to_bits);
            // Spread all three components across the word. The high bits
            // of the wrapping product select a slot in this power-of-two table.
            let mixed = (key[0] ^ key[1].rotate_left(21) ^ key[2].rotate_left(42))
                .wrapping_mul(0x9e37_79b9_7f4a_7c15);
            let index = (mixed >> (u64::BITS - recent.len().ilog2())) as usize;
            image[pixel] = match recent[index] {
                Some((old, colour)) if old == key => colour,
                _ => {
                    let colour = self.shade(unit);
                    recent[index] = Some((key, colour));
                    colour
                }
            };
        }
    }

    /// `np.clip(base * shade(n), 0, 255).astype(np.uint8)` for one unit normal.
    #[inline(always)]
    fn shade(&self, n: [f64; 3]) -> [u8; 3] {
        let diff_k = clip(dot(n, self.key), 0.0, 1.0);
        let diff_f = clip(dot(n, self.fill), 0.0, 1.0);
        let fresnel = (1.0 - clip(n[2], 0.0, 1.0)).powf(self.rim_power);
        let specular = clip(dot(n, self.half), 0.0, 1.0).powf(self.specular_power);
        let key = self.key_strength * diff_k;
        let fill = self.fill_strength * diff_f;
        let rim = self.rim_strength * fresnel;
        let shine = self.specular_strength * specular;
        let channel = |c: usize| {
            let diffuse = ((self.ambient + key * self.key_colour[c]) + fill * self.fill_colour[c])
                * self.body[c];
            let rgb = clip((diffuse + rim * self.rim_colour[c]) + shine, 0.0, 1.0);
            // float64 -> uint8 truncates like NumPy's cast of an in-range value.
            clip(self.base[c] * rgb, 0.0, 255.0) as u8
        };
        [channel(0), channel(1), channel(2)]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lighting() -> Shader {
        Shader {
            key: [0.36, -0.48, 0.8],
            fill: [0.0, 0.6, 0.8],
            half: [0.28, 0.0, 0.96],
            key_colour: [0.94, 0.92, 0.9],
            fill_colour: [0.8, 0.9, 1.0],
            rim_colour: [1.0, 0.8, 0.9],
            body: [0.83, 0.55, 0.38],
            ambient: 0.23,
            key_strength: 0.7,
            fill_strength: 0.4,
            rim_strength: 0.3,
            rim_power: 2.5,
            specular_strength: 0.14,
            specular_power: 36.0,
            base: [255.0; 3],
        }
    }

    #[test]
    fn dispatched_lighting_matches_the_portable_fused_order() {
        let shader = lighting();
        let normals = [
            shader.key,
            shader.fill,
            shader.half,
            [0.6, 0.0, -0.8],
            [0.0; 3],
        ];
        let mut pixels = [[0; 3]; 5];
        shader.paint(&mut pixels, normals.into_iter().enumerate());
        assert_eq!(pixels, normals.map(|n| shader.shade(n)));
    }

    #[test]
    fn interpolates_and_shades_each_winner_in_the_portable_order() {
        let shader = lighting();
        let corners = [[1e16, 0.0, 0.0], [-1e16, 0.0, 0.0], [1.0, 0.0, 0.0]];
        let oblique = [[1.0, 2.0, -2.0]; 3];
        let hits = [
            (3, [0.25, 0.25, 0.5], &corners),
            (0, [0.5, 0.5, 0.0], &corners),
            (2, [0.5, 0.25, 0.25], &oblique),
        ];
        let mut pixels = [[9; 3]; 4];
        shader.paint(
            &mut pixels,
            hits.into_iter().map(|(i, w, n)| (i, interpolate(w, n))),
        );
        assert_eq!(
            pixels,
            [
                shader.shade([0.0; 3]),
                [9; 3],
                shader.shade([1.0 / 3.0, 2.0 / 3.0, -2.0 / 3.0]),
                shader.shade([1.0, 0.0, 0.0]),
            ]
        );
    }

    fn key_only() -> Shader {
        Shader {
            key: [0.0, 0.0, 1.0],
            key_colour: [1.0; 3],
            body: [1.0; 3],
            ambient: 0.0,
            key_strength: 1.0,
            fill_strength: 0.0,
            rim_strength: 0.0,
            specular_strength: 0.0,
            ..lighting()
        }
    }

    #[test]
    fn keeps_per_channel_rounding_at_lighting_boundaries() {
        let shader = Shader {
            base: [255.0, 111.0, 30.0],
            ..key_only()
        };
        let normals = [
            [0.0, 0.0, -1.0],
            [0.0, 0.0, 1.0],
            [0.75_f64.sqrt(), 0.0, 0.5],
        ];
        let expected = [[0; 3], [255, 111, 30], [127, 55, 15]];
        let mut pixels = [[0; 3]; 3];
        shader.paint_inner(&mut pixels, normals.into_iter().enumerate());
        assert_eq!(pixels, expected);
        pixels.fill([9; 3]);
        shader.paint(&mut pixels, normals.into_iter().enumerate());
        assert_eq!(pixels, expected);
    }

    #[test]
    fn shades_repeated_and_distinct_normals_throughout_a_large_batch() {
        let shader = lighting();
        let normals: Vec<_> = (0..4096)
            .flat_map(|i| {
                let z = f64::from(i) / 2048.0 - 1.0;
                let unit = [(1.0 - z * z).sqrt(), 0.0, z];
                [shader.fill, unit, shader.half, unit]
            })
            .collect();
        let check = |pixels: &[[u8; 3]]| {
            for (i, &normal) in normals.iter().enumerate() {
                assert_eq!(pixels[i], shader.shade(normal), "pixel {i}");
            }
        };
        let mut pixels = vec![[0; 3]; normals.len()];
        shader.paint_inner(&mut pixels, normals.iter().copied().enumerate());
        check(&pixels);
        pixels.fill([0; 3]);
        shader.paint(&mut pixels, normals.iter().copied().enumerate());
        check(&pixels);
    }

    #[test]
    fn separates_the_last_colour_by_normal_and_shader() {
        let shader = Shader {
            base: [254.0, 128.0, 64.0],
            ..key_only()
        };
        let mut pixels = [[0; 3]; 5];
        let a = [0.75_f64.sqrt(), 0.0, 0.5];
        let b = [a[0], a[1], 0.5_f64.next_down()];
        shader.paint(&mut pixels, [a, a, b, a].into_iter().enumerate());
        let dark = Shader {
            key_strength: 0.0,
            ..shader
        };
        dark.paint(&mut pixels, std::iter::once((4, a)));
        assert_eq!(
            pixels,
            [
                [127, 64, 32],
                [127, 64, 32],
                [126, 63, 31],
                [127, 64, 32],
                [0; 3]
            ]
        );
    }

    #[test]
    fn preserves_interpolation_in_both_pixel_orders() {
        let corners = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]];
        let weights = [[0.25, 0.25, 0.5], [0.5, 0.25, 0.25]];
        let (pixels, ordered) = ordered_normals(&[[2, 0], [1, 0]], &weights, &[corners]);
        let direct = weights.map(|w| interpolate(w, &corners));
        assert_eq!(pixels, [1, 2]);
        assert_eq!(ordered, [direct[1], direct[0]]);
        assert_eq!(direct[0][2], 2.0 / 6.0_f64.sqrt());
    }

    #[test]
    fn orders_by_pixel_and_keeps_zero_normals() {
        let up = [[0.0, 0.0, 2.0]; 3];
        let zero = [[0.0; 3]; 3];
        let (pixels, normals) = ordered_normals(
            &[[9, 0], [3, 1]],
            &[[0.25, 0.25, 0.5], [1.0, 0.0, 0.0]],
            &[up, zero],
        );
        assert_eq!(pixels, [3, 9]);
        assert_eq!(normals, [[0.0, 0.0, 0.0], [0.0, 0.0, 1.0]]);
    }
}
