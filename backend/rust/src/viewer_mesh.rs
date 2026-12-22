//! Encode a triangle soup as the compact mesh the browser viewer decodes.
//!
//! The browser previews a mesh; it does not measure or slice it. Corners that
//! share a position are welded exactly, triangles without area are dropped,
//! the triangles are ordered for the vertex cache, and positions are quantized
//! to 16 bits per axis over the mesh's bounds (4 µm on a 250 mm part). The
//! vertex and index streams are then compressed with meshoptimizer's codecs,
//! which the browser decodes with the decoder three.js ships.
//!
//! Layout, little-endian:
//!
//! | Offset | Field |
//! | --- | --- |
//! | 0 | magic `PSVM` |
//! | 4 | format, `u32` |
//! | 8 | vertex count, `u32` |
//! | 12 | index count, `u32` (three per triangle) |
//! | 16 | bounds minimum, `3 × f32` |
//! | 28 | bounds extent, `3 × f32`; a position is `min + q / 65535 × extent` |
//! | 40 | colour flag `u8`, then `r`, `g`, `b` |
//! | 44 | encoded vertex bytes, `u32` |
//! | 48 | encoded index bytes, `u32` |
//! | 52 | the vertex stream (stride 8: `x`, `y`, `z`, `0` as `u16`), then the index stream |

use meshopt::{
    encode_index_buffer, encode_vertex_buffer_level, generate_vertex_remap, optimize_vertex_cache,
    remap_index_buffer, remap_vertex_buffer,
};

pub const MAGIC: [u8; 4] = *b"PSVM";
/// Bumped with any change to the layout or to what a field means.
pub const FORMAT: u32 = 1;
pub const HEADER_BYTES: usize = 52;
/// The largest STL the viewer accepts (256 MiB) holds this many triangles.
pub const MAX_TRIANGLES: usize = 5_368_709;
/// meshoptimizer's vertex codec version; the browser decoder reads 0 and 1.
const VERTEX_CODEC_VERSION: i32 = 1;
/// meshoptimizer's default compression level.
const VERTEX_CODEC_LEVEL: i32 = 2;
const QUANTIZED: f64 = 65_535.0;

#[derive(Debug, PartialEq, Eq)]
pub enum EncodeError {
    /// Not a whole number of triangles, or more than the viewer accepts.
    Shape,
    /// A coordinate is NaN or infinite.
    NonFinite,
    /// Every triangle collapses to a line or a point.
    NoGeometry,
    /// The codec refused its input; never expected for a valid index buffer.
    Codec,
}

/// Encode `positions`, nine `f32` per triangle, with an optional uniform colour.
pub fn encode(positions: &[f32], color: Option<[u8; 3]>) -> Result<Vec<u8>, EncodeError> {
    if positions.is_empty()
        || !positions.len().is_multiple_of(9)
        || positions.len() / 9 > MAX_TRIANGLES
    {
        return Err(EncodeError::Shape);
    }
    if !positions.iter().all(|value| value.is_finite()) {
        return Err(EncodeError::NonFinite);
    }
    // Weld on the exact bit pattern of each corner. Normalize -0 to +0 first so
    // the two spellings of zero share a vertex.
    let corners: Vec<[u32; 3]> = positions
        .as_chunks::<3>()
        .0
        .iter()
        .map(|corner| corner.map(|value| (value + 0.0).to_bits()))
        .collect();
    let (unique, remap) = generate_vertex_remap(&corners, None);
    let welded = remap_vertex_buffer(&corners, unique, &remap);
    let mut indices: Vec<u32> = remap_index_buffer(None, corners.len(), &remap)
        .as_chunks::<3>()
        .0
        .iter()
        .filter(|triangle| has_area(&welded, *triangle))
        .flatten()
        .copied()
        .collect();
    if indices.is_empty() {
        return Err(EncodeError::NoGeometry);
    }
    indices = optimize_vertex_cache(&indices, unique);
    // Order vertices by first use and drop those only collapsed triangles used.
    // meshopt 0.7's `optimize_vertex_fetch_remap` truncates its table to the
    // used count although the table is indexed by the old vertex, so a
    // collapsed triangle in the middle of the soup would index past its end.
    let mut slots = vec![u32::MAX; unique];
    let mut points: Vec<[f32; 3]> = Vec::new();
    for index in &mut indices {
        let slot = &mut slots[*index as usize];
        if *slot == u32::MAX {
            *slot = u32::try_from(points.len()).map_err(|_| EncodeError::Shape)?;
            points.push(welded[*index as usize].map(f32::from_bits));
        }
        *index = *slot;
    }
    let used = points.len();

    let mut lower = [f32::INFINITY; 3];
    let mut upper = [f32::NEG_INFINITY; 3];
    for point in &points {
        for axis in 0..3 {
            lower[axis] = lower[axis].min(point[axis]);
            upper[axis] = upper[axis].max(point[axis]);
        }
    }
    let extent: [f32; 3] = std::array::from_fn(|axis| upper[axis] - lower[axis]);
    let quantized: Vec<[u16; 4]> = points
        .iter()
        .map(|point| {
            let mut out = [0u16; 4];
            for axis in 0..3 {
                if extent[axis] > 0.0 {
                    let unit =
                        (f64::from(point[axis]) - f64::from(lower[axis])) / f64::from(extent[axis]);
                    out[axis] = (unit.clamp(0.0, 1.0) * QUANTIZED).round() as u16;
                }
            }
            out
        })
        .collect();

    let vertex_stream =
        encode_vertex_buffer_level(&quantized, VERTEX_CODEC_LEVEL, Some(VERTEX_CODEC_VERSION))
            .map_err(|_| EncodeError::Codec)?;
    let index_stream = encode_index_buffer(&indices, used).map_err(|_| EncodeError::Codec)?;

    let mut bytes = Vec::with_capacity(HEADER_BYTES + vertex_stream.len() + index_stream.len());
    bytes.extend_from_slice(&MAGIC);
    bytes.extend_from_slice(&FORMAT.to_le_bytes());
    bytes.extend_from_slice(
        &u32::try_from(used)
            .map_err(|_| EncodeError::Shape)?
            .to_le_bytes(),
    );
    bytes.extend_from_slice(
        &u32::try_from(indices.len())
            .map_err(|_| EncodeError::Shape)?
            .to_le_bytes(),
    );
    for value in lower.iter().chain(extent.iter()) {
        bytes.extend_from_slice(&value.to_le_bytes());
    }
    match color {
        Some([r, g, b]) => bytes.extend_from_slice(&[1, r, g, b]),
        None => bytes.extend_from_slice(&[0, 0, 0, 0]),
    }
    for stream in [&vertex_stream, &index_stream] {
        bytes.extend_from_slice(
            &u32::try_from(stream.len())
                .map_err(|_| EncodeError::Codec)?
                .to_le_bytes(),
        );
    }
    bytes.extend_from_slice(&vertex_stream);
    bytes.extend_from_slice(&index_stream);
    Ok(bytes)
}

/// Whether a welded triangle spans an area: its corners differ and do not lie
/// on one line. The cross product is exact in `f64` for coordinates within a
/// few orders of magnitude of each other, which covers any printable part.
fn has_area(welded: &[[u32; 3]], triangle: &[u32]) -> bool {
    let [a, b, c] = [triangle[0], triangle[1], triangle[2]]
        .map(|index| welded[index as usize].map(|bits| f64::from(f32::from_bits(bits))));
    let ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
    let ac = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
    let cross = [
        ab[1] * ac[2] - ab[2] * ac[1],
        ab[2] * ac[0] - ab[0] * ac[2],
        ab[0] * ac[1] - ab[1] * ac[0],
    ];
    cross != [0.0; 3]
}
