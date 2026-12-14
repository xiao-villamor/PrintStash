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
pub fn interpolate([w0, w1, w2]: [f64; 3], [n0, n1, n2]: &[[f64; 3]; 3]) -> [f64; 3] {
    let v = [0, 1, 2].map(|axis| (w0 * n0[axis] + w1 * n1[axis]) + w2 * n2[axis]);
    let length = ((v[0] * v[0] + v[1] * v[1]) + v[2] * v[2]).sqrt();
    let divisor = if length == 0.0 { 1.0 } else { length };
    v.map(|value| value / divisor)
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
    /// `np.clip(base * shade(n), 0, 255).astype(np.uint8)` for one unit normal.
    pub fn pixel(&self, n: [f64; 3]) -> [u8; 3] {
        #[cfg(target_arch = "x86_64")]
        if std::is_x86_feature_detected!("fma") {
            // SAFETY: the CPU supports FMA. Both paths use the same explicit
            // mul_add order, including when verifying against the host BLAS.
            return unsafe { self.pixel_fma(n) };
        }
        self.shade(n)
    }

    #[cfg(target_arch = "x86_64")]
    #[target_feature(enable = "fma")]
    fn pixel_fma(&self, n: [f64; 3]) -> [u8; 3] {
        self.shade(n)
    }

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
        [0, 1, 2].map(|c| {
            let diffuse = ((self.ambient + key * self.key_colour[c]) + fill * self.fill_colour[c])
                * self.body[c];
            let rgb = clip((diffuse + rim * self.rim_colour[c]) + shine, 0.0, 1.0);
            // float64 -> uint8 truncates like NumPy's cast of an in-range value.
            clip(self.base[c] * rgb, 0.0, 255.0) as u8
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dispatched_lighting_matches_the_portable_fused_order() {
        let shader = Shader {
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
        };
        for normal in [
            shader.key,
            shader.fill,
            shader.half,
            [0.6, 0.0, -0.8],
            [0.0; 3],
        ] {
            assert_eq!(shader.pixel(normal), shader.shade(normal));
        }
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
