//! Verify that the isolated ZIP kernel stages exact bytes and checks the CRC.
use std::{
    fs,
    io::{Cursor, Write},
};

use printstash_native::zip_fixture::visit_fixture;
use zip::{CompressionMethod, ZipWriter, write::SimpleFileOptions};

const PAYLOAD: &[u8] = b"solid synthetic\nendsolid synthetic\n";

fn make_archive() -> Vec<u8> {
    let mut writer = ZipWriter::new(Cursor::new(Vec::new()));
    writer
        .start_file(
            "synthetic.stl",
            SimpleFileOptions::default().compression_method(CompressionMethod::Deflated),
        )
        .unwrap();
    writer.write_all(PAYLOAD).unwrap();
    writer.finish().unwrap().into_inner()
}

#[test]
fn stages_exact_deflated_member() {
    let scratch = tempfile::tempdir().unwrap();
    let source = scratch.path().join("source.zip");
    fs::write(&source, make_archive()).unwrap();
    let output = scratch.path().join("output");
    fs::create_dir(&output).unwrap();
    assert_eq!(
        visit_fixture(&source, Some(&output)).unwrap(),
        PAYLOAD.len() as u64
    );
    assert_eq!(fs::read(output.join("000.stl")).unwrap(), PAYLOAD);
}

#[test]
fn rejects_member_with_invalid_crc() {
    let scratch = tempfile::tempdir().unwrap();
    let source = scratch.path().join("source.zip");
    let mut archive = make_archive();
    let central = archive
        .windows(4)
        .position(|bytes| bytes == b"PK\x01\x02")
        .unwrap();
    archive[14] ^= 1;
    archive[central + 16] ^= 1;
    fs::write(&source, archive).unwrap();
    assert_eq!(
        visit_fixture(&source, None).unwrap_err().kind(),
        std::io::ErrorKind::InvalidData
    );
}

#[test]
fn preserves_the_selection_digest() {
    use printstash_native::zip_selection::{SelectedMember, SelectionLimits, verify_selection};

    let scratch = tempfile::tempdir().unwrap();
    let source = scratch.path().join("source.zip");
    let bytes = make_archive();
    fs::write(&source, &bytes).unwrap();
    let mut archive = zip::ZipArchive::new(Cursor::new(bytes)).unwrap();
    let entry = archive.by_index(0).unwrap();
    let member = SelectedMember {
        index: 0,
        name: "synthetic.stl".to_owned(),
        size: PAYLOAD.len() as u64,
        compressed_size: entry.compressed_size(),
        crc32: entry.crc32(),
    };
    let limits = SelectionLimits {
        entries: 1,
        entry_bytes: member.size,
        total_bytes: member.size,
    };
    let hashes = verify_selection::<std::io::Error>(&source, &[member], limits, || Ok(())).unwrap();
    assert_eq!(
        hashes,
        ["98aab410ee2d2908a1725688f5186a453e156c089a63bb682eaccc9ea5f49bc9"]
    );
}
