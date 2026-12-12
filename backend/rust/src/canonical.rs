//! Corner permutations for canonical hash rows. Quantization, exact vertex
//! lookup, byte serialization and sampling stay with the fingerprint recipe.

/// Return offsets into the flattened input faces for one grid and winding.
/// Equal cells retain corner order, including when several share the minimum.
pub fn corner_order(cells: Vec<[i64; 3]>, insensitive: bool) -> Vec<[u32; 3]> {
    assert!(cells.len() <= u32::MAX as usize / 3);
    let mut ranked = Vec::with_capacity(cells.len());
    for (index, row) in cells.into_iter().enumerate() {
        let mut order = [0, 1, 2];
        if insensitive {
            order.sort_by_key(|&i| row[i]);
        } else {
            let first = (0..3).min_by_key(|&i| row[i]).unwrap();
            order.rotate_left(first);
        }
        let keys = order.map(|i| row[i]);
        let corners = order.map(|i| (3 * index + i) as u32);
        ranked.push((keys, corners));
    }

    // Every offset in an earlier face precedes every offset in a later one.
    // The second tuple member therefore breaks ties exactly like stable
    // lexsort, without a separate permutation or a stable sort's scratch.
    ranked.sort_unstable();
    ranked.into_iter().map(|(_, order)| order).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn orders_equal_keys_by_original_corner_and_face() {
        let cells = vec![[2, 1, 1], [1, 1, 2], [1, 2, 1], [0, 2, 3]];
        assert_eq!(
            corner_order(cells.clone(), false),
            [[9, 10, 11], [1, 2, 0], [3, 4, 5], [6, 7, 8]]
        );
        assert_eq!(
            corner_order(cells, true),
            [[9, 10, 11], [1, 2, 0], [3, 4, 5], [6, 8, 7]]
        );
    }
}
