//! Camera rotation in the order of the host BLAS's three-column product.
//! The adapter verifies this order, including signed zeros, before use.

// Older x86 BLAS kernels round the product before the add. Avoid
// software FMA on those processors. Other architectures keep the fused
// order. The adapter verifies the result against the installed BLAS.
const BASELINE_FUSED: bool = !cfg!(target_arch = "x86_64");

#[derive(Clone, Copy)]
pub struct Rotation {
    pub center: [f64; 3],
    pub rows: [[f64; 3]; 3],
}

impl Rotation {
    /// Translate in float64 before applying the camera. The three-term
    /// accumulation starts at +0, just like the unscaled GEMM result.
    #[inline(always)]
    fn apply<const FUSED: bool>(&self, points: &mut [[f64; 3]]) {
        for p in points {
            let [x, y, z] = [0, 1, 2].map(|i| p[i] - self.center[i]);
            *p = self.rows.map(|[a, b, c]| {
                if FUSED {
                    z.mul_add(c, y.mul_add(b, x.mul_add(a, 0.0)))
                } else {
                    ((0.0 + x * a) + y * b) + z * c
                }
            });
        }
    }

    #[cfg(target_arch = "x86_64")]
    #[target_feature(enable = "fma")]
    fn apply_fma(&self, points: &mut [[f64; 3]]) {
        self.apply::<true>(points);
    }

    pub fn rotate(&self, points: &mut [[f64; 3]]) {
        #[cfg(target_arch = "x86_64")]
        if std::is_x86_feature_detected!("fma") {
            // SAFETY: dispatch once per block after checking the host CPU.
            return unsafe { self.apply_fma(points) };
        }
        self.apply::<BASELINE_FUSED>(points);
    }
}

#[inline(always)]
fn apply_vertices<const FUSED: bool>(vertices: &mut [[f32; 3]], rows: [[f32; 3]; 3]) {
    for p in vertices {
        let [x, y, z] = *p;
        *p = rows.map(|[a, b, c]| {
            if FUSED {
                z.mul_add(c, y.mul_add(b, x.mul_add(a, 0.0)))
            } else {
                ((0.0 + x * a) + y * b) + z * c
            }
        });
    }
}

/// Studio positions have already been centered in float64. Rotate them in
/// float32 as in the portable projected view, retaining its screen precision.
pub fn rotate_vertices(vertices: &mut [[f32; 3]], rows: [[f32; 3]; 3]) {
    #[cfg(target_arch = "x86_64")]
    #[target_feature(enable = "fma")]
    fn apply_fma(vertices: &mut [[f32; 3]], rows: [[f32; 3]; 3]) {
        apply_vertices::<true>(vertices, rows);
    }

    #[cfg(target_arch = "x86_64")]
    if std::is_x86_feature_detected!("fma") {
        // SAFETY: this block uses exactly the tested instruction set.
        return unsafe { apply_fma(vertices, rows) };
    }
    apply_vertices::<BASELINE_FUSED>(vertices, rows);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_products_round_before_adding_and_start_at_positive_zero() {
        // (1 + e) * (1 - e) rounds to 1. Fusing the subtraction keeps -e².
        let e = f64::EPSILON;
        let camera = Rotation {
            center: [0.0; 3],
            rows: [[1.0, 1.0 - e, 1.0]; 3],
        };
        let mut points = [[-1.0, 1.0 + e, 0.0], [-0.0; 3]];
        let mut fused = points;
        camera.apply::<false>(&mut points);
        camera.apply::<true>(&mut fused);
        assert_eq!(points.map(|p| p.map(f64::to_bits)), [[0; 3]; 2]);
        assert_eq!(fused[0], [-e * e; 3]);

        let e = f32::EPSILON;
        let rows = [[1.0, 1.0 - e, 1.0]; 3];
        let mut vertices = [[-1.0, 1.0 + e, 0.0], [-0.0; 3]];
        let mut fused = vertices;
        apply_vertices::<false>(&mut vertices, rows);
        apply_vertices::<true>(&mut fused, rows);
        assert_eq!(vertices.map(|v| v.map(f32::to_bits)), [[0; 3]; 2]);
        assert_eq!(fused[0], [-e * e; 3]);
    }

    #[test]
    fn removes_a_large_origin_before_rotating_each_axis() {
        let camera = Rotation {
            center: [1e12, 1e12, 1e12],
            rows: [[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
        };
        let mut points = [[1e12 + 0.25, 1e12 - 2.0, 1e12 + 3.0], camera.center];
        camera.rotate(&mut points);
        assert_eq!(points[0], [2.0, 0.25, 3.0]);
        assert_eq!(points[1].map(f64::to_bits), [0; 3]);
    }
}
