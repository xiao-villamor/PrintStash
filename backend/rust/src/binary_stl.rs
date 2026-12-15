//! Bounded binary STL decoding and streaming evidence. Only the nine little-
//! endian coordinates are evidence. The stored normal and attribute are
//! ignored, and the digest is over the unrotated native float64 positions.
use sha2::{Digest, Sha256};

const RECORD_BYTES: usize = 50;
pub const MAX_BLOCK_FACES: usize = 8192;
pub type Triangle = [[f64; 3]; 3];

#[derive(Debug, PartialEq, Eq)]
pub enum Refusal {
    Block,
    Coordinate,
}

pub fn records(data: &[u8]) -> Result<&[[u8; RECORD_BYTES]], Refusal> {
    let (records, remainder) = data.as_chunks::<RECORD_BYTES>();
    if !remainder.is_empty() || !(1..=MAX_BLOCK_FACES).contains(&records.len()) {
        return Err(Refusal::Block);
    }
    Ok(records)
}

/// Ignore normal and attribute bytes even when their bits encode a NaN.
#[inline]
pub fn decode(record: &[u8; RECORD_BYTES]) -> Result<Triangle, Refusal> {
    let mut triangle = [[0.0; 3]; 3];
    for (field, out) in record[12..48]
        .chunks_exact(4)
        .zip(triangle.as_flattened_mut())
    {
        let value = f32::from_le_bytes(field.try_into().expect("four-byte field"));
        if !value.is_finite() {
            return Err(Refusal::Coordinate);
        }
        *out = f64::from(value);
    }
    Ok(triangle)
}

pub struct Scan {
    triangles: Vec<Triangle>,
    coordinates: Sha256,
    lower: [f64; 3],
    upper: [f64; 3],
    count: usize,
}

impl Default for Scan {
    fn default() -> Self {
        Self {
            triangles: Vec::new(),
            coordinates: Sha256::new(),
            lower: [f64::INFINITY; 3],
            upper: [f64::NEG_INFINITY; 3],
            count: 0,
        }
    }
}

pub struct Evidence {
    pub count: usize,
    pub digest: [u8; 32],
    pub lower: [f64; 3],
    pub upper: [f64; 3],
}

impl Scan {
    /// Scratch may be rotated in place only after all evidence for the
    /// block is complete. A rejected record cannot advance that evidence.
    pub fn push(&mut self, data: &[u8]) -> Result<&mut [Triangle], Refusal> {
        let records = records(data)?;
        let count = self
            .count
            .checked_add(records.len())
            .ok_or(Refusal::Block)?;
        let (mut lower, mut upper) = (self.lower, self.upper);
        self.triangles.resize(records.len(), [[0.0; 3]; 3]);
        for (record, triangle) in records.iter().zip(&mut self.triangles) {
            *triangle = decode(record)?;
            for point in triangle.iter() {
                for (axis, &value) in point.iter().enumerate() {
                    // NumPy keeps the later operand when two extrema tie,
                    // including positive and negative zero.
                    if value <= lower[axis] {
                        lower[axis] = value;
                    }
                    if value >= upper[axis] {
                        upper[axis] = value;
                    }
                }
            }
        }
        self.coordinates
            .update(bytemuck::cast_slice(&self.triangles));
        self.count = count;
        self.lower = lower;
        self.upper = upper;
        Ok(&mut self.triangles)
    }

    pub fn evidence(&self) -> Option<Evidence> {
        (self.count != 0).then(|| Evidence {
            count: self.count,
            digest: self.coordinates.clone().finalize().into(),
            lower: self.lower,
            upper: self.upper,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn record(values: [f32; 9]) -> [u8; RECORD_BYTES] {
        // Bit patterns outside the coordinates may include NaN normals.
        let mut bytes = [0xff; RECORD_BYTES];
        for (out, value) in bytes[12..48].chunks_exact_mut(4).zip(values) {
            out.copy_from_slice(&value.to_le_bytes());
        }
        bytes
    }

    #[test]
    fn decodes_finite_binary_corners_without_using_stored_normals() {
        let coords = [-0.0, 1.0, 2.0, 0.0, -2.0, 5.0, 9.0, 0.5, 1.0];
        let expected = coords.map(f64::from);
        let mut scan = Scan::default();
        let triangles = scan.push(&record(coords)).unwrap();
        assert_eq!(
            bytemuck::cast_slice::<_, u8>(triangles),
            bytemuck::bytes_of(&expected)
        );
        triangles[0][0] = [111.0; 3];
        let result = scan.evidence().unwrap();
        assert_eq!(result.count, 1);
        assert_eq!(result.lower, [0.0, -2.0, 1.0]);
        assert_eq!(result.upper, [9.0, 1.0, 5.0]);
        let digest: [u8; 32] = Sha256::digest(bytemuck::bytes_of(&expected)).into();
        assert_eq!(result.digest, digest);
    }

    #[test]
    fn refuses_incomplete_or_overbudget_blocks() {
        let mut scan = Scan::default();
        for n in [
            0,
            RECORD_BYTES - 1,
            RECORD_BYTES + 1,
            (MAX_BLOCK_FACES + 1) * RECORD_BYTES,
        ] {
            assert_eq!(scan.push(&vec![0; n]).unwrap_err(), Refusal::Block);
            assert!(scan.evidence().is_none());
        }
        let block = vec![0; MAX_BLOCK_FACES * RECORD_BYTES];
        assert_eq!(scan.push(&block).unwrap().len(), MAX_BLOCK_FACES);
    }

    #[test]
    fn keeps_a_rejected_coordinate_out_of_scan_evidence() {
        let mut scan = Scan::default();
        scan.push(&record([2.0; 9])).unwrap();
        let before = scan.evidence().unwrap();
        for invalid in [f32::NAN, f32::NEG_INFINITY, f32::INFINITY] {
            let mut last = [4.0; 9];
            last[8] = invalid;
            let block = [record([-7.0; 9]), record(last)].concat();
            assert_eq!(scan.push(&block).unwrap_err(), Refusal::Coordinate);
            let result = scan.evidence().unwrap();
            assert_eq!(result.count, 1);
            assert_eq!(result.digest, before.digest);
            assert_eq!(result.lower, before.lower);
            assert_eq!(result.upper, before.upper);
        }
    }
}
