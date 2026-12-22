//! The viewer mesh keeps every visible triangle at 16-bit precision and the
//! browser decoder can read what the encoder writes.
use meshopt::{decode_index_buffer, decode_vertex_buffer};
use printstash_native::viewer_mesh::{EncodeError, FORMAT, HEADER_BYTES, MAGIC, encode};

struct Decoded {
    triangles: Vec<[[f32; 3]; 3]>,
    vertices: usize,
    color: Option<[u8; 3]>,
}

fn u32_at(bytes: &[u8], at: usize) -> usize {
    u32::from_le_bytes(bytes[at..at + 4].try_into().unwrap()) as usize
}

fn f32_at(bytes: &[u8], at: usize) -> f32 {
    f32::from_le_bytes(bytes[at..at + 4].try_into().unwrap())
}

fn decode(bytes: &[u8]) -> Decoded {
    assert_eq!(bytes[0..4], MAGIC);
    assert_eq!(u32_at(bytes, 4), FORMAT as usize);
    let (vertices, indices) = (u32_at(bytes, 8), u32_at(bytes, 12));
    let lower: [f32; 3] = std::array::from_fn(|axis| f32_at(bytes, 16 + 4 * axis));
    let extent: [f32; 3] = std::array::from_fn(|axis| f32_at(bytes, 28 + 4 * axis));
    let color = (bytes[40] == 1).then(|| [bytes[41], bytes[42], bytes[43]]);
    let (vertex_bytes, index_bytes) = (u32_at(bytes, 44), u32_at(bytes, 48));
    assert_eq!(bytes.len(), HEADER_BYTES + vertex_bytes + index_bytes);
    let stream = &bytes[HEADER_BYTES..];
    let points: Vec<[u16; 4]> = decode_vertex_buffer(&stream[..vertex_bytes], vertices).unwrap();
    let order: Vec<u32> = decode_index_buffer(&stream[vertex_bytes..], indices).unwrap();
    let position = |index: u32| -> [f32; 3] {
        let q = points[index as usize];
        std::array::from_fn(|axis| lower[axis] + f32::from(q[axis]) / 65535.0 * extent[axis])
    };
    Decoded {
        triangles: order
            .as_chunks::<3>()
            .0
            .iter()
            .map(|corners| corners.map(position))
            .collect(),
        vertices,
        color,
    }
}

/// A closed cube: 12 triangles over 8 corners, 20 mm on a side, offset in space.
fn cube() -> Vec<f32> {
    let c = |x: f32, y: f32, z: f32| [100.0 + 20.0 * x, -5.0 + 20.0 * y, 3.0 + 20.0 * z];
    let faces = [
        [(0., 0., 0.), (1., 1., 0.), (1., 0., 0.)],
        [(0., 0., 0.), (0., 1., 0.), (1., 1., 0.)],
        [(0., 0., 1.), (1., 0., 1.), (1., 1., 1.)],
        [(0., 0., 1.), (1., 1., 1.), (0., 1., 1.)],
        [(0., 0., 0.), (1., 0., 0.), (1., 0., 1.)],
        [(0., 0., 0.), (1., 0., 1.), (0., 0., 1.)],
        [(0., 1., 0.), (1., 1., 1.), (1., 1., 0.)],
        [(0., 1., 0.), (0., 1., 1.), (1., 1., 1.)],
        [(0., 0., 0.), (0., 0., 1.), (0., 1., 1.)],
        [(0., 0., 0.), (0., 1., 1.), (0., 1., 0.)],
        [(1., 0., 0.), (1., 1., 0.), (1., 1., 1.)],
        [(1., 0., 0.), (1., 1., 1.), (1., 0., 1.)],
    ];
    faces
        .iter()
        .flat_map(|face| face.iter().flat_map(|&(x, y, z)| c(x, y, z)))
        .collect()
}

fn sorted(mut triangles: Vec<[[f32; 3]; 3]>) -> Vec<[[u32; 3]; 3]> {
    // Compare as sets of triangles with each triangle's winding kept: rotate
    // the smallest corner first.
    let mut keys: Vec<[[u32; 3]; 3]> = triangles
        .drain(..)
        .map(|t| {
            let key = t.map(|p| p.map(|v| (v * 1000.0).round() as i64 as u32));
            let first = (0..3).min_by_key(|&i| key[i]).unwrap();
            [key[first], key[(first + 1) % 3], key[(first + 2) % 3]]
        })
        .collect();
    keys.sort();
    keys
}

#[test]
fn round_trips_every_triangle_with_its_winding() {
    let source = cube();
    let encoded = encode(&source, None).unwrap();
    let decoded = decode(&encoded);
    assert_eq!(decoded.vertices, 8, "the 36 corners weld into the cube's 8");
    assert_eq!(decoded.color, None);
    let expected: Vec<[[f32; 3]; 3]> = source
        .as_chunks::<9>()
        .0
        .iter()
        .map(|t| [[t[0], t[1], t[2]], [t[3], t[4], t[5]], [t[6], t[7], t[8]]])
        .collect();
    assert_eq!(sorted(decoded.triangles), sorted(expected));
}

#[test]
fn quantizes_within_one_step_of_the_bounds() {
    // A long thin part: the step on each axis follows that axis's extent.
    let source: Vec<f32> = vec![
        0.0, 0.0, 0.0, 250.0, 0.0, 0.0, 0.123_456, 1.0, 0.25, //
        0.0, 0.0, 0.0, 0.123_456, 1.0, 0.25, 77.777, 0.5, 0.1,
    ];
    let decoded = decode(&encode(&source, None).unwrap());
    let expected = [
        [0.0, 0.0, 0.0],
        [250.0, 0.0, 0.0],
        [0.123_456, 1.0, 0.25],
        [77.777, 0.5, 0.1],
    ];
    let step = [250.0 / 65535.0, 1.0 / 65535.0, 0.25 / 65535.0];
    for triangle in decoded.triangles {
        for point in triangle {
            let nearest = expected
                .iter()
                .min_by(|a, b| {
                    let d = |q: &[f32; 3]| (0..3).map(|i| (q[i] - point[i]).abs()).sum::<f32>();
                    d(a).total_cmp(&d(b))
                })
                .unwrap();
            for axis in 0..3 {
                assert!((nearest[axis] - point[axis]).abs() <= step[axis] * 0.51 + 1e-5);
            }
        }
    }
}

#[test]
fn keeps_the_uniform_colour() {
    let decoded = decode(&encode(&cube(), Some([0x12, 0xab, 0xff])).unwrap());
    assert_eq!(decoded.color, Some([0x12, 0xab, 0xff]));
}

#[test]
fn drops_collapsed_triangles_with_their_corners() {
    // A line ahead of the cube, so the corners it alone used come first.
    let mut source = vec![-50.0, -50.0, 0.0, -40.0, -40.0, 0.0, -30.0, -30.0, 0.0];
    source.extend(cube());
    // A sliver whose corners all sit on one position, far outside the cube.
    source.extend_from_slice(&[
        900.0, 900.0, 900.0, 900.0, 900.0, 900.0, 900.0, 900.0, 900.0,
    ]);
    // A triangle with two equal corners.
    source.extend_from_slice(&[0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0]);
    // Three distinct corners on one line, far outside the cube.
    source.extend_from_slice(&[500.0, 0.0, 0.0, 600.0, 0.0, 0.0, 700.0, 0.0, 0.0]);
    let decoded = decode(&encode(&source, None).unwrap());
    assert_eq!(decoded.triangles.len(), 12);
    assert_eq!(decoded.vertices, 8);
}

#[test]
fn welds_both_spellings_of_zero() {
    let source = vec![
        0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, -0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0,
    ];
    assert_eq!(decode(&encode(&source, None).unwrap()).vertices, 4);
}

#[test]
fn refuses_what_is_not_a_mesh() {
    assert_eq!(encode(&[], None), Err(EncodeError::Shape));
    assert_eq!(encode(&[0.0; 8], None), Err(EncodeError::Shape));
    let mut invalid = cube();
    invalid[4] = f32::NAN;
    assert_eq!(encode(&invalid, None), Err(EncodeError::NonFinite));
    assert_eq!(encode(&[1.0; 9], None), Err(EncodeError::NoGeometry));
    assert_eq!(
        encode(&[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 2.0, 0.0, 0.0], None),
        Err(EncodeError::NoGeometry)
    );
}

/// The browser decodes `frontend/src/lib/__tests__/fixtures/tetrahedron.psvm`
/// in `viewer-mesh-format.test.ts`; this keeps the two sides on one format.
/// `UPDATE_VIEWER_MESH_FIXTURE=1 cargo test` rewrites it after a format change.
#[test]
fn matches_the_fixture_the_browser_decodes() {
    let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../frontend/src/lib/__tests__/fixtures/tetrahedron.psvm");
    // Four corners, one written as -0, with one triangle repeated as a sliver.
    let source = [
        0.0, 0.0, 0.0, 0.0, 10.0, 0.0, 10.0, 0.0, 0.0, //
        -0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 0.0, 20.0, //
        0.0, 0.0, 0.0, 0.0, 0.0, 20.0, 0.0, 10.0, 0.0, //
        10.0, 0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 0.0, 20.0, //
        5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 6.0, 6.0, 6.0,
    ];
    let encoded = encode(&source, Some([0xe5, 0x30, 0x42])).unwrap();
    if std::env::var_os("UPDATE_VIEWER_MESH_FIXTURE").is_some() {
        std::fs::write(&fixture, &encoded).unwrap();
    }
    assert_eq!(std::fs::read(&fixture).unwrap(), encoded);
}
