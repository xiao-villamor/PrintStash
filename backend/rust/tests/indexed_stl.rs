//! Indexing preserves the exact first representative and source corner order.
use std::{
    io::Write,
    time::{Duration, Instant},
};

use printstash_native::indexed_stl::{BinaryStlLimits, indexed_binary_stl};

fn fixture(vertices: &[[f32; 3]; 3]) -> tempfile::NamedTempFile {
    let mut file = tempfile::NamedTempFile::new().unwrap();
    let mut header = [0; 84];
    header[..5].copy_from_slice(b"solid");
    header[80] = 1;
    file.write_all(&header).unwrap();
    for _ in 0..3 {
        file.write_all(&f32::NAN.to_le_bytes()).unwrap();
    }
    for value in vertices.iter().flatten() {
        file.write_all(&value.to_le_bytes()).unwrap();
    }
    file.write_all(&[0; 2]).unwrap();
    file
}

fn limits() -> BinaryStlLimits {
    BinaryStlLimits {
        source_bytes: 4096,
        faces: 1,
        deadline: Instant::now() + Duration::from_secs(5),
    }
}

#[test]
fn indexes_in_first_corner_order() {
    let source = fixture(&[[0.0, 0.0, 0.0], [1.0, 2.0, 3.0], [0.0, 0.0, 0.0]]);
    let mesh = indexed_binary_stl(source.path(), &limits()).unwrap();
    assert_eq!(mesh.vertices, [[0.0, 0.0, 0.0], [1.0, 2.0, 3.0]]);
    assert_eq!(mesh.corners, [0, 1, 0]);
    assert!(mesh.overrides.is_empty());
}

#[test]
fn retains_exact_positions_across_a_quantized_weld() {
    let near = 1e-10_f32;
    let source = fixture(&[[0.0, 0.0, 0.0], [near, 0.0, 0.0], [-0.0, 0.0, 0.0]]);
    let mesh = indexed_binary_stl(source.path(), &limits()).unwrap();
    assert_eq!(mesh.vertices[0][0].to_bits(), 0.0_f64.to_bits());
    assert_eq!(mesh.corners, [0, 0, 0]);
    assert_eq!(mesh.overrides[0], (1, [near as f64, 0.0, 0.0]));
    assert_eq!(mesh.overrides[1].1[0].to_bits(), (-0.0_f64).to_bits());
}

#[test]
fn rejects_a_nonfinite_vertex() {
    let source = fixture(&[[f32::INFINITY, 0.0, 0.0], [1.0, 2.0, 3.0], [0.0, 0.0, 0.0]]);
    assert!(indexed_binary_stl(source.path(), &limits()).is_err());
}

#[test]
fn rejects_a_short_record() {
    let source = fixture(&[[0.0, 0.0, 0.0]; 3]);
    source.as_file().set_len(133).unwrap();
    assert!(indexed_binary_stl(source.path(), &limits()).is_err());
}

#[test]
fn refuses_an_expired_scan() {
    let source = fixture(&[[0.0, 0.0, 0.0]; 3]);
    let limited = BinaryStlLimits {
        deadline: Instant::now(),
        ..limits()
    };
    let result = indexed_binary_stl(source.path(), &limited);
    assert!(matches!(result, Err(error) if error.kind() == std::io::ErrorKind::TimedOut));
}

#[test]
fn refuses_a_source_over_the_byte_limit() {
    let source = fixture(&[[0.0, 0.0, 0.0]; 3]);
    let limited = BinaryStlLimits {
        source_bytes: 133,
        ..limits()
    };
    let result = indexed_binary_stl(source.path(), &limited);
    assert!(matches!(result, Err(error) if error.to_string() == "binary STL exceeds read limits"));
}
