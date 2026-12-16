//! Widen lib3mf's mesh buffers for the 3MF scene reader in one pass each.
//!
//! The reference widens float32 positions to float64, multiplies them by the
//! package unit, then checks finiteness and the largest magnitude in separate
//! passes over temporary arrays. Here every coordinate is widened, scaled
//! with the same IEEE double product and checked as it is written. The loop
//! is plain scalar code, so the baseline target vectorises it and no CPU
//! feature is required.

/// Positions per block. The check is folded within a block without branches
/// so the loop vectorises, and a refused mesh stops at the end of its block.
const BLOCK: usize = 4096;

/// Write `source * unit` into `target`, element for element. Returns false
/// as soon as a block holds a scaled coordinate that is not finite or whose
/// magnitude exceeds `reach`; `target` is then partly written and must be
/// discarded. Signed zeros are kept and `reach` itself is accepted.
///
/// # Panics
///
/// If the slices differ in length.
pub fn scale_positions(source: &[f32], unit: f64, reach: f64, target: &mut [f64]) -> bool {
    assert_eq!(
        source.len(),
        target.len(),
        "position buffers differ in length"
    );
    for (from, to) in source.chunks(BLOCK).zip(target.chunks_mut(BLOCK)) {
        let mut within = true;
        for (&value, slot) in from.iter().zip(to.iter_mut()) {
            let scaled = f64::from(value) * unit;
            *slot = scaled;
            // NaN compares false and an infinity exceeds any finite reach.
            within &= scaled.abs() <= reach;
        }
        if !within {
            return false;
        }
    }
    true
}

/// Copy lib3mf's unsigned triangle indices into the scene's signed indices.
///
/// # Panics
///
/// If the slices differ in length.
pub fn widen_indices(source: &[u32], target: &mut [i64]) {
    assert_eq!(source.len(), target.len(), "index buffers differ in length");
    for (&index, slot) in source.iter().zip(target.iter_mut()) {
        *slot = i64::from(index);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const REACH: f64 = 65_536.0;

    fn scaled(source: &[f32], unit: f64) -> Option<Vec<f64>> {
        let mut target = vec![f64::NAN; source.len()];
        scale_positions(source, unit, REACH, &mut target).then_some(target)
    }

    #[test]
    fn scales_with_the_double_product() {
        let source = [0.1_f32, -3.75, 1.0e-30, 65_536.0 / 25.4];
        let expected: Vec<f64> = source.iter().map(|&v| f64::from(v) * 25.4).collect();
        let actual = scaled(&source, 25.4).unwrap();
        assert_eq!(
            actual.iter().map(|v| v.to_bits()).collect::<Vec<_>>(),
            expected.iter().map(|v| v.to_bits()).collect::<Vec<_>>()
        );
    }

    #[test]
    fn keeps_signed_zero() {
        let actual = scaled(&[-0.0, 0.0], 1000.0).unwrap();
        assert_eq!(actual[0].to_bits(), (-0.0_f64).to_bits());
        assert_eq!(actual[1].to_bits(), 0.0_f64.to_bits());
    }

    #[test]
    fn accepts_the_reach_itself() {
        assert!(scaled(&[65_536.0, -65_536.0], 1.0).is_some());
        assert!(scaled(&[65_536.0_f32.next_up()], 1.0).is_none());
        assert!(scaled(&[(-65_536.0_f32).next_down()], 1.0).is_none());
    }

    #[test]
    fn refuses_a_value_that_scaling_carries_past_the_reach() {
        assert!(scaled(&[6_553.5], 10.0).is_some());
        assert!(scaled(&[6_554.0], 10.0).is_none());
    }

    #[test]
    fn refuses_non_finite_values_in_any_block() {
        for bad in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
            for at in [0, BLOCK - 1, BLOCK, 2 * BLOCK + 5] {
                let mut source = vec![1.0_f32; 2 * BLOCK + 6];
                source[at] = bad;
                assert!(scaled(&source, 1.0).is_none(), "{bad} at {at}");
            }
        }
    }

    #[test]
    fn accepts_an_empty_mesh() {
        assert_eq!(scaled(&[], 1.0), Some(vec![]));
    }

    #[test]
    fn widens_every_index() {
        let source = [0, 1, u32::MAX, 7];
        let mut target = [0_i64; 4];
        widen_indices(&source, &mut target);
        assert_eq!(target, [0, 1, i64::from(u32::MAX), 7]);
    }
}
