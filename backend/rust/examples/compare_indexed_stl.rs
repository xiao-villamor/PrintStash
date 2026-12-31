//! Compare indexed decoding against materialization followed by the existing weld.
use std::{
    io,
    path::Path,
    time::{Duration, Instant},
};

use printstash_native::{
    indexed_stl::{BinaryStlLimits, indexed_binary_stl, visit_binary_stl},
    weld::stl_weld,
};

fn limits() -> BinaryStlLimits {
    BinaryStlLimits {
        source_bytes: 1 << 30,
        faces: 20_000_000,
        deadline: Instant::now() + Duration::from_secs(45),
    }
}

fn compare(path: &Path) -> io::Result<(Duration, Duration, usize, usize, usize)> {
    let start = Instant::now();
    let mut expanded = Vec::new();
    visit_binary_stl(path, &limits(), |point| expanded.push(point))?;
    let count = expanded.len();
    let mut first = vec![0; count];
    let mut inverse = vec![0; count];
    // Exactly sized and disjoint buffers over the validated finite vertices.
    let distinct = unsafe {
        stl_weld(
            expanded.as_ptr(),
            count,
            first.as_mut_ptr(),
            inverse.as_mut_ptr(),
        )
    };
    let reference_elapsed = start.elapsed();

    let start = Instant::now();
    let direct = indexed_binary_stl(path, &limits())?;
    let candidate_elapsed = start.elapsed();

    assert_eq!(direct.vertices.len(), distinct);
    assert_eq!(direct.corners, inverse);
    for (point, &source) in direct.vertices.iter().zip(&first[..distinct]) {
        assert_eq!(
            point.map(f64::to_bits),
            expanded[source as usize].map(f64::to_bits)
        );
    }
    let mut overrides = direct.overrides.iter().peekable();
    for (index, (&vertex, original)) in direct.corners.iter().zip(expanded).enumerate() {
        let restored = match overrides.peek() {
            Some((corner, _)) if *corner == index => overrides.next().unwrap().1,
            _ => direct.vertices[vertex as usize],
        };
        assert_eq!(restored.map(f64::to_bits), original.map(f64::to_bits));
    }
    assert!(overrides.next().is_none());

    Ok((
        reference_elapsed,
        candidate_elapsed,
        count,
        distinct,
        direct.overrides.len(),
    ))
}

fn main() -> io::Result<()> {
    for (index, path) in std::env::args_os().skip(1).enumerate() {
        let (reference, candidate, count, distinct, overrides) = compare(Path::new(&path))?;
        println!(
            "{index},{},{},{count},{distinct},{overrides}",
            reference.as_nanos(),
            candidate.as_nanos()
        );
    }
    Ok(())
}
