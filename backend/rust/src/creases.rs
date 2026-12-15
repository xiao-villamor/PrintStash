//! Studio corner normals for small fans of faces sharing one welded position.
//! Adjacency uses a head per position and reuses the copied position IDs as
//! next pointers. No degree-by-degree matrix is needed for common vertices.

pub const MAX_FACES: usize = 2_000_000;
pub const MAX_POSITIONS: usize = 3 * MAX_FACES;
// Some BLAS implementations reorder float32 sums at 32 terms. The adapter
// checks every supported degree and disables the kernel if any one differs.
// Keep smaller fans eligible and let NumPy resolve the entire larger fan.
pub const MAX_DEGREE: usize = 31;
type Normal = [f32; 3];

#[derive(Debug)]
pub struct InvalidCreases;

pub struct Creases {
    pub normals: Vec<Normal>,
    pub pending: Vec<u32>,
}

#[derive(Clone, Copy)]
struct Corner {
    index: usize,
    normal: Normal,
    weighted: Normal,
}

// The face vectors are unit length (or zero). Two three-term dot products
// may differ by several ulps if the BLAS kernel fuses multiply-adds. Keep
// NumPy's classification whenever that rounding could affect a threshold.
const MARGIN: f32 = 4.0 * f32::EPSILON;

fn blend(fan: &[Corner], output: &mut [Normal], crease: f32, coplanar: f32) -> bool {
    for own in fan {
        let [x, y, z] = own.normal;
        let mut sum = [0.0; 3];
        let mut varied = false;
        let mut uncertain = false;
        for other in fan {
            let [a, b, c] = other.normal;
            let dot = (x * a + y * b) + z * c;
            if (dot - crease).abs() <= MARGIN {
                return false;
            }
            if dot >= crease {
                varied |= dot < coplanar - MARGIN;
                uncertain |= (dot - coplanar).abs() <= MARGIN;
                for (value, contribution) in sum.iter_mut().zip(other.weighted) {
                    *value += contribution;
                }
            }
        }
        if uncertain && !varied {
            return false;
        }
        let [a, b, c] = sum;
        let length = ((a * a + b * b) + c * c).sqrt();
        output[own.index] = if varied && length > 0.0 {
            sum.map(|v| v / length)
        } else {
            own.normal
        };
    }
    true
}

/// Return complete pending fans in position order, then source corner order.
/// The reference overwrites every corner of a pending fan before publishing.
pub fn calculate(
    normals: &[Normal],
    angles: &[f32],
    mut positions: Vec<i32>,
    position_count: usize,
    crease: f32,
    coplanar: f32,
) -> Result<Creases, InvalidCreases> {
    if !(1..=MAX_FACES).contains(&normals.len())
        || angles.len() != 3 * normals.len()
        || positions.len() != angles.len()
        || !(1..=MAX_POSITIONS).contains(&position_count)
        || !(0.0..1.0).contains(&crease)
        || !(crease..1.0).contains(&coplanar)
        || !normals
            .as_flattened()
            .iter()
            .all(|v| (-1.0..=1.0).contains(v))
        || !angles
            .iter()
            .all(|v| (0.0..=std::f32::consts::PI).contains(v))
    {
        return Err(InvalidCreases);
    }
    // Link backwards so traversing the fan preserves float32 summation order.
    let mut heads = vec![-1; position_count];
    for (i, slot) in positions.iter_mut().enumerate().rev() {
        let head = heads.get_mut(*slot as usize).ok_or(InvalidCreases)?;
        *slot = std::mem::replace(head, i as i32);
    }
    let mut output = vec![[0.0; 3]; positions.len()];
    let mut pending = Vec::new();
    let mut fan = Vec::with_capacity(MAX_DEGREE);
    for head in heads.into_iter().filter(|&id| id >= 0) {
        fan.clear();
        let mut current = head;
        while current >= 0 && fan.len() < MAX_DEGREE {
            let index = current as usize;
            let normal = normals[index / 3];
            let weighted = normal.map(|v| v * angles[index]);
            fan.push(Corner {
                index,
                normal,
                weighted,
            });
            current = positions[index];
        }
        if current < 0 && blend(&fan, &mut output, crease, coplanar) {
            continue;
        }
        current = head;
        while current >= 0 {
            pending.push(current as u32);
            current = positions[current as usize];
        }
    }
    Ok(Creases {
        normals: output,
        pending,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    const CREASE: f32 = 0.866_025_4;
    const FLAT: f32 = 0.999_999;

    #[test]
    fn preserves_ordered_sums_and_exact_flat_faces() {
        let normals = [[1.0, 0.0, 0.0], [0.96, 0.28, 0.0], [-1.0, 0.0, 0.0]];
        let out = calculate(
            &normals,
            &[1.0; 9],
            vec![0, 1, 1, 0, 2, 2, 0, 4, 4],
            5,
            CREASE,
            FLAT,
        )
        .unwrap();
        assert!(out.pending.is_empty());
        assert_eq!(out.normals[1], normals[0]);
        assert_eq!(out.normals[4], normals[1]);
        assert_eq!(out.normals[6], normals[2]);
        let length = (1.96f32 * 1.96 + 0.28 * 0.28).sqrt();
        assert_eq!(out.normals[0], [1.96 / length, 0.28 / length, 0.0]);
        assert_eq!(out.normals[0], out.normals[3]);
    }

    #[test]
    fn resolves_31_neighbours_and_defers_the_complete_32_corner_fan() {
        let positions = (0..63).map(|i| i % 2).collect();
        let normal = [1.0, 0.0, 0.0];
        let out = calculate(&[normal; 21], &[1.0; 63], positions, 2, CREASE, FLAT).unwrap();
        assert_eq!(out.pending, (0..63).step_by(2).collect::<Vec<_>>());
        for i in (1..63).step_by(2) {
            assert_eq!(out.normals[i], normal);
        }
    }

    #[test]
    fn defers_numerical_boundaries_and_large_fans() {
        let normals = [[1.0, 0.0, 0.0], [CREASE, 0.5, 0.0]];
        let out = calculate(&normals, &[1.0; 6], vec![3, 1, 2, 3, 4, 1], 5, CREASE, FLAT).unwrap();
        assert_eq!(out.pending, [1, 5, 0, 3]);
        let out = calculate(
            &[[1.0, 0.0, 0.0]; 12],
            &[1.0; 36],
            vec![0; 36],
            1,
            CREASE,
            FLAT,
        )
        .unwrap();
        assert_eq!(out.pending, (0..36).collect::<Vec<_>>());
    }
}
