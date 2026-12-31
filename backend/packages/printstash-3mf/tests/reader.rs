//! End-to-end reads of packages built here, with analytic oracles.

use std::io::Write;
use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};

use printstash_3mf::{Budget, Limits, ReadError, Reason, Topology, Volume, measure_path};
use zip::write::SimpleFileOptions;

const CORE: &str = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02";
const RELS: &str = r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="m" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" Target="/3D/3dmodel.model"/></Relationships>"#;

/// The 10 × 20 × 30 tetrahedron whose volume is 1000 mm³.
fn tetrahedron(id: u32) -> String {
    format!(
        r#"<object id="{id}" type="model"><mesh><vertices><vertex x="0" y="0" z="0"/><vertex x="10" y="0" z="0"/><vertex x="1" y="20" z="0"/><vertex x="2" y="3" z="30"/></vertices><triangles><triangle v1="0" v2="2" v3="1"/><triangle v1="0" v2="1" v3="3"/><triangle v1="0" v2="3" v3="2"/><triangle v1="1" v2="2" v3="3"/></triangles></mesh></object>"#
    )
}

fn model(resources: &str, build: &str) -> String {
    format!(
        r#"<?xml version="1.0" encoding="UTF-8"?><model xmlns="{CORE}" unit="millimeter"><resources>{resources}</resources><build>{build}</build></model>"#
    )
}

fn package(entries: &[(&str, &str)]) -> PathBuf {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let path = std::env::temp_dir().join(format!(
        "printstash-3mf-test-{}-{}.3mf",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    let mut writer = zip::ZipWriter::new(std::fs::File::create(&path).unwrap());
    for (name, body) in entries {
        writer
            .start_file(
                *name,
                SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated),
            )
            .unwrap();
        writer.write_all(body.as_bytes()).unwrap();
    }
    writer.finish().unwrap();
    path
}

fn opc(model: &str) -> PathBuf {
    package(&[("_rels/.rels", RELS), ("3D/3dmodel.model", model)])
}

fn read(path: &PathBuf, budget: Budget) -> Result<printstash_3mf::Measurement, ReadError> {
    let outcome = measure_path(path, budget, Topology::PerResource, Limits::default()).result;
    std::fs::remove_file(path).ok();
    outcome
}

fn close(a: f64, b: f64) -> bool {
    (a - b).abs() <= 1e-7 || (a - b).abs() <= 1e-7 * a.abs().max(b.abs())
}

#[test]
fn measures_a_core_tetrahedron() {
    let measured = read(
        &opc(&model(&tetrahedron(1), r#"<item objectid="1"/>"#)),
        Budget::default(),
    )
    .unwrap();
    assert_eq!(measured.dimensions(), [10.0, 20.0, 30.0]);
    assert_eq!(measured.triangle_count, 4);
    let Volume::Measured(volume) = measured.volume else {
        panic!("{:?}", measured.volume)
    };
    assert!(close(volume, 1000.0));
}

#[test]
fn keeps_every_placement_of_a_shared_resource() {
    let build = r#"<item objectid="1"/><item objectid="1" transform="1 0 0 0 1 0 0 0 1 50 0 0"/>"#;
    let measured = read(&opc(&model(&tetrahedron(1), build)), Budget::default()).unwrap();
    assert_eq!(
        (
            measured.instances,
            measured.resources,
            measured.triangle_count
        ),
        (2, 1, 8)
    );
    assert_eq!(measured.dimensions(), [60.0, 20.0, 30.0]);
}

#[test]
fn reads_a_package_without_opc_from_the_conventional_root() {
    let path = package(&[(
        "3D/3dmodel.model",
        &model(&tetrahedron(1), r#"<item objectid="1"/>"#),
    )]);
    assert!(read(&path, Budget::default()).is_ok());
}

#[test]
fn ignores_a_broken_part_that_nothing_reaches() {
    let path = package(&[
        ("_rels/.rels", RELS),
        (
            "3D/3dmodel.model",
            &model(&tetrahedron(1), r#"<item objectid="1"/>"#),
        ),
        ("3D/unused.model", "broken<xml"),
    ]);
    assert!(read(&path, Budget::default()).is_ok());
}

#[test]
fn admits_exactly_the_face_budget() {
    let path = opc(&model(&tetrahedron(1), r#"<item objectid="1"/>"#));
    assert!(read(&path, Budget::new(4, 1 << 20).unwrap()).is_ok());
}

#[test]
fn refuses_one_unique_face_over_the_budget() {
    let path = opc(&model(&tetrahedron(1), r#"<item objectid="1"/>"#));
    assert_eq!(
        read(&path, Budget::new(3, 1 << 20).unwrap()),
        Err(Reason::ResourceLimit.into())
    );
}

#[test]
fn refuses_expanded_faces_over_the_budget() {
    let build = r#"<item objectid="1"/><item objectid="1"/>"#;
    let path = opc(&model(&tetrahedron(1), build));
    assert_eq!(
        read(&path, Budget::new(7, 1 << 20).unwrap()),
        Err(Reason::SceneResourceLimit.into())
    );
}

#[test]
fn refuses_xml_beyond_the_byte_budget() {
    let path = opc(&model(&tetrahedron(1), r#"<item objectid="1"/>"#));
    assert_eq!(
        read(&path, Budget::new(4, 64).unwrap()),
        Err(Reason::ArchiveResourceLimit.into())
    );
}

#[test]
fn refuses_an_invalid_budget() {
    assert_eq!(Budget::new(0, 1), Err(Reason::InvalidSceneBudget.into()));
    assert_eq!(
        Budget::new(2_000_001, 1),
        Err(Reason::InvalidSceneBudget.into())
    );
    assert_eq!(Budget::new(1, 0), Err(Reason::InvalidSceneBudget.into()));
}

#[test]
fn refuses_a_missing_resource() {
    let path = opc(&model(&tetrahedron(1), r#"<item objectid="2"/>"#));
    assert_eq!(
        read(&path, Budget::default()),
        Err(Reason::MissingResource.into())
    );
}

#[test]
fn refuses_a_package_without_build_items() {
    let path = opc(&model(&tetrahedron(1), ""));
    assert_eq!(
        read(&path, Budget::default()),
        Err(Reason::EmptyScene.into())
    );
}

#[test]
fn refuses_a_file_that_is_not_a_zip() {
    let path =
        std::env::temp_dir().join(format!("printstash-3mf-not-zip-{}.3mf", std::process::id()));
    std::fs::write(&path, b"not a zip").unwrap();
    assert_eq!(
        read(&path, Budget::default()),
        Err(Reason::Invalid3mf.into())
    );
}

#[test]
fn cli_reports_a_refusal_as_a_versioned_answer() {
    let path = opc(&model(&tetrahedron(1), r#"<item objectid="2"/>"#));
    let output = Command::new(env!("CARGO_BIN_EXE_printstash-3mf"))
        .args(["measure", path.to_str().unwrap()])
        .output()
        .unwrap();
    std::fs::remove_file(&path).ok();
    assert!(output.status.success());
    let body: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(body["contract"], "printstash-3mf/measure@1");
    assert_eq!(body["outcome"], "refused");
    assert_eq!(body["class"], "invalid");
    assert_eq!(body["reason"], "missing_resource");
}

#[test]
fn cli_rejects_misuse_with_a_usage_error() {
    let output = Command::new(env!("CARGO_BIN_EXE_printstash-3mf"))
        .arg("measure")
        .output()
        .unwrap();
    assert_eq!(output.status.code(), Some(2));
}
