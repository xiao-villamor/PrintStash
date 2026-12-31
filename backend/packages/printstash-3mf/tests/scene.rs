//! The library API end to end: scenes from any source, global topology,
//! per-operation limits, cancellation and concurrent use.

mod common;

use std::io::{self, Cursor, Read, Seek, SeekFrom, Write};
use std::path::Path;
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use common::*;
use printstash_3mf::contract::{MAX_ARCHIVE_ENTRIES, MAX_XML_TOKEN_BYTES};
use printstash_3mf::{
    Budget, CancelToken, Control, ErrorClass, Interruption, Limits, NotEvaluated, ReadError, Scene,
    Telemetry, Topology, TopologyBudget, Volume, VolumeCause, measure, read_scene,
    read_scene_observed, read_scene_path,
};

fn read(bytes: &[u8]) -> Result<Scene, ReadError> {
    read_scene(Cursor::new(bytes), Budget::default(), &Control::unlimited())
}

fn global() -> Topology {
    Topology::Global(TopologyBudget::new(2_000_000).unwrap())
}

fn measured(volume: Volume) -> f64 {
    match volume {
        Volume::Measured(value) => value,
        other => panic!("expected a measured volume, got {other:?}"),
    }
}

#[test]
fn a_scene_exposes_unique_resources_and_every_placement() {
    let build = r#"<item objectid="2"/><item objectid="1" transform="1 0 0 0 1 0 0 0 1 5 0 0"/><item objectid="2" transform="-1 0 0 0 1 0 0 0 1 0 0 0"/>"#;
    let resources = object(1, &tetrahedron()) + &object(2, &tetrahedron());
    let scene = read(&opc(&model(&resources, build))).unwrap();
    // Resources in reference order; instances in build order, by index.
    let ids: Vec<u32> = scene.resources().iter().map(|r| r.key().id).collect();
    assert_eq!(ids, [1, 2]);
    assert_eq!(scene.instance_resources(), [1, 0, 1]);
    assert_eq!(scene.transforms()[1][0][3], 5.0);
    assert_eq!(scene.transforms()[2][0][0], -1.0);
    assert_eq!(scene.resources()[0].vertices(), tetrahedron().0);
    assert_eq!(scene.resources()[0].triangles(), tetrahedron().1);
    assert_eq!(
        scene.part_name(scene.resources()[0].key()),
        "3D/3dmodel.model"
    );
    assert_eq!(scene.triangle_count(), 12);
    assert_eq!(
        scene.footprint_bytes(),
        2 * (4 * 24 + 4 * 12) + 3 * (4 + 96)
    );
}

#[test]
fn reads_core_elements_through_an_escaped_namespace() {
    let main = model(&object(1, &tetrahedron()), &items([1])).replace("/core/", "/c&#111;re/");

    let scene = read(&opc(&main)).unwrap();

    assert_eq!(scene.resources()[0].triangles(), tetrahedron().1);
}

#[test]
fn reads_core_vertices_after_a_local_prefix_rebinding() {
    let mesh = tetrahedron();
    let resource = object(1, &mesh).replace("<vertex ", "<c:vertex ").replace(
        "<vertices>",
        &format!(
            r#"<vertices xmlns:c="{CORE}"><c:vertex xmlns:c="urn:custom" x="99" y="99" z="99"/>"#
        ),
    );
    let source = model(&resource, &items([1]));

    let scene = read(&opc(&source)).unwrap();

    assert_eq!(scene.resources()[0].vertices(), mesh.0);
}

#[test]
fn locates_the_model_through_an_escaped_opc_namespace() {
    let main = model(&object(1, &tetrahedron()), &items([1]));
    let relationships = RELS
        .replace("/relationships", "/relati&#x6F;nships")
        .replace("/3D/3dmodel.model", "/3D/custom.model");
    let bytes = package_with(
        &[("_rels/.rels", &relationships), ("3D/custom.model", &main)],
        zip::CompressionMethod::Deflated,
    );

    let scene = read(&bytes).unwrap();

    assert_eq!(
        scene.part_name(scene.resources()[0].key()),
        "3D/custom.model"
    );
}

#[test]
fn refuses_an_undeclared_entity_in_a_used_namespace() {
    let main = model(&object(1, &tetrahedron()), &items([1])).replace("/core/", "/c&unknown;re/");

    let error = read(&opc(&main)).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf");
}

#[test]
fn bytes_and_paths_read_the_same_scene() {
    let bytes = opc(&model(&object(1, &tetrahedron()), &items([1])));
    let path =
        std::env::temp_dir().join(format!("printstash-3mf-scene-{}.3mf", std::process::id()));
    std::fs::write(&path, &bytes).unwrap();
    let from_path = read_scene_path(&path, Budget::default(), &Control::unlimited());
    std::fs::remove_file(&path).ok();
    assert_eq!(from_path.unwrap(), read(&bytes).unwrap());
}

#[test]
fn a_missing_file_is_an_invalid_source() {
    let missing = read_scene_path(
        Path::new("/nonexistent/printstash.3mf"),
        Budget::default(),
        &Control::unlimited(),
    );
    assert_eq!(missing.unwrap_err().class(), ErrorClass::Invalid);
}

#[test]
fn a_scene_is_shareable_between_threads() {
    fn assert_send_sync<T: Send + Sync>() {}
    assert_send_sync::<Scene>();
    assert_send_sync::<CancelToken>();
}

#[test]
fn open_objects_that_close_together_are_measured_by_the_global_step() {
    let scene = read(&split_box_package(4, 10.0)).unwrap();
    let local = measure(&scene, Topology::PerResource, &Control::unlimited()).unwrap();
    assert_eq!(local.volume, Volume::TopologyRequired);
    let resolved = measure(&scene, global(), &Control::unlimited()).unwrap();
    assert!(close(measured(resolved.volume), 1000.0));
    assert_eq!(resolved.welded_vertices, Some(6 * 4 * 4 + 2));
    assert_eq!(resolved.dimensions(), local.dimensions());
    assert_eq!(resolved.triangle_count, 6 * 2 * 16);
}

#[test]
fn pieces_in_parts_with_different_units_weld_in_millimetres() {
    // The top in centimetres in its own part, the rest in millimetres.
    let mut sides = gridded_box_sides(2, 10.0);
    let top = sides.remove(5);
    let top_cm = (
        top.0.iter().map(|p| p.map(|v| v / 10.0)).collect(),
        top.1.clone(),
    );
    let rest: String = sides
        .iter()
        .enumerate()
        .map(|(at, side)| object(at as u32 + 1, side))
        .collect();
    let lid = r#"<object id="9"><components><component p:path="/3D/lid.model" objectid="1"/></components></object>"#;
    let main = model(&(rest + lid), &items([1, 2, 3, 4, 5, 9]));
    let part = model_in("centimeter", &object(1, &top_cm), "");
    let bytes = package_with(
        &[
            ("_rels/.rels", RELS),
            ("3D/3dmodel.model", &main),
            ("3D/lid.model", &part),
        ],
        zip::CompressionMethod::Deflated,
    );
    let scene = read(&bytes).unwrap();
    assert_eq!(scene.parts().len(), 2);
    let resolved = measure(&scene, global(), &Control::unlimited()).unwrap();
    assert!(close(measured(resolved.volume), 1000.0));
}

#[test]
fn pieces_that_never_close_stay_unavailable() {
    let sides = gridded_box_sides(2, 10.0);
    let resources: String = sides[..5]
        .iter()
        .enumerate()
        .map(|(at, side)| object(at as u32 + 1, side))
        .collect();
    let scene = read(&opc(&model(&resources, &items(1..=5)))).unwrap();
    let resolved = measure(&scene, global(), &Control::unlimited()).unwrap();
    assert_eq!(
        resolved.volume,
        Volume::Unavailable(VolumeCause::NotWatertight)
    );
}

#[test]
fn the_global_step_respects_its_own_face_budget() {
    let scene = read(&split_box_package(2, 10.0)).unwrap();
    let faces = scene.triangle_count() as usize;
    let within = Topology::Global(TopologyBudget::new(faces).unwrap());
    let over = Topology::Global(TopologyBudget::new(faces - 1).unwrap());
    let control = Control::unlimited();
    assert!(matches!(
        measure(&scene, within, &control).unwrap().volume,
        Volume::Measured(_)
    ));
    assert_eq!(
        measure(&scene, over, &control).unwrap().volume,
        Volume::TopologyNotEvaluated(NotEvaluated::FaceBudget)
    );
}

#[test]
fn a_real_slicer_project_matches_the_reference() {
    let path =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../testdata/Spatula_Printables_IS.3mf");
    let control = Control::unlimited();
    let scene = read_scene_path(&path, Budget::default(), &control).unwrap();
    let measured_scene = measure(&scene, Topology::PerResource, &control).unwrap();
    // Pinned from scene_measurements.measure_scene on the same file.
    let reference_min = [61.260641, 78.5498461, -0.10957455000000005];
    let reference_max = [187.26064100000002, 132.5480379, 4.3199997];
    for axis in 0..3 {
        assert!(close(measured_scene.bounds_min[axis], reference_min[axis]));
        assert!(close(measured_scene.bounds_max[axis], reference_max[axis]));
    }
    assert_eq!(measured_scene.triangle_count, 6704);
    assert!(close(measured(measured_scene.volume), 12106.237782010332));
}

#[test]
fn the_memory_ceiling_is_exact() {
    let bytes = closed_box_package(8, 10.0);
    let probe = Control::unlimited();
    let scene = read_scene(Cursor::new(&bytes), Budget::default(), &probe).unwrap();
    measure(&scene, global(), &probe).unwrap();
    let peak = probe.peak_bytes();
    assert!(peak >= scene.footprint_bytes());

    let at_peak = Control::new(Limits::default().with_max_memory(peak));
    let scene = read_scene(Cursor::new(&bytes), Budget::default(), &at_peak).unwrap();
    assert!(measure(&scene, global(), &at_peak).is_ok());
    assert_eq!(at_peak.used_bytes(), 0);

    let under = Control::new(Limits::default().with_max_memory(peak - 1));
    let refused = read_scene(Cursor::new(&bytes), Budget::default(), &under)
        .and_then(|scene| measure(&scene, global(), &under));
    let error = refused.unwrap_err();
    assert_eq!(error, ReadError::Interrupted(Interruption::MemoryLimit));
    assert_eq!(error.class(), ErrorClass::Budget);
    assert_eq!(under.used_bytes(), 0);
}

#[test]
fn a_mesh_larger_than_the_ceiling_is_refused_before_it_is_loaded() {
    let bytes = closed_box_package(16, 10.0);
    let control = Control::new(Limits::default().with_max_memory(64 * 1024));
    let refused = read_scene(Cursor::new(&bytes), Budget::default(), &control);
    assert_eq!(
        refused.unwrap_err(),
        ReadError::Interrupted(Interruption::MemoryLimit)
    );
    // Nothing near the mesh arrays (3k vertices, 6k faces) was reserved.
    assert!(control.peak_bytes() <= 64 * 1024);
}

fn with_extra_members(count: usize, zip64_footer: Option<Box<[u8]>>) -> Vec<u8> {
    let source = model(&object(1, &tetrahedron()), &items([1]));
    let mut writer = zip::ZipWriter::new(Cursor::new(Vec::new()));
    if let Some(footer) = zip64_footer {
        writer.set_raw_zip64_extensible_data_sector(footer);
    }
    let stored =
        zip::write::SimpleFileOptions::default().compression_method(zip::CompressionMethod::Stored);
    writer.start_file("3D/3dmodel.model", stored).unwrap();
    writer.write_all(source.as_bytes()).unwrap();
    for index in 1..count {
        writer.start_file(format!("extra/{index}"), stored).unwrap();
    }
    writer.finish().unwrap().into_inner()
}

struct CountReads<'a> {
    inner: Cursor<&'a [u8]>,
    bytes: &'a mut usize,
}

impl Read for CountReads<'_> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let count = self.inner.read(buf)?;
        *self.bytes += count;
        Ok(count)
    }
}

impl Seek for CountReads<'_> {
    fn seek(&mut self, position: SeekFrom) -> io::Result<u64> {
        self.inner.seek(position)
    }
}

#[test]
fn admits_the_archive_entry_limit() {
    let bytes = with_extra_members(MAX_ARCHIVE_ENTRIES, None);

    let scene = read(&bytes).unwrap();

    assert_eq!(scene.triangle_count(), 4);
}

#[test]
fn rejects_excess_archive_entries_before_reading_the_directory() {
    let bytes = with_extra_members(MAX_ARCHIVE_ENTRIES + 1, None);
    let mut bytes_read = 0;
    let source = CountReads {
        inner: Cursor::new(&bytes),
        bytes: &mut bytes_read,
    };

    let error = read_scene(source, Budget::default(), &Control::unlimited()).unwrap_err();

    assert_eq!(error.code(), "archive_resource_limit");
    // The footer search fits here, while the central directory alone does not.
    assert!(bytes_read < 160 * 1024, "read {bytes_read} bytes");
}

#[test]
fn charges_archive_index_metadata_before_reading_it() {
    let bytes = with_extra_members(MAX_ARCHIVE_ENTRIES, None);
    let control = Control::new(Limits::default().with_max_memory(160 * 1024));

    let error = read_scene(Cursor::new(&bytes), Budget::default(), &control).unwrap_err();

    assert_eq!(error.code(), "memory_limit");
    assert_eq!(control.used_bytes(), 0);
}

#[test]
fn reads_a_package_with_a_zip64_footer() {
    let bytes = with_extra_members(1, Some(Box::new([])));

    let scene = read(&bytes).unwrap();

    assert_eq!(scene.triangle_count(), 4);
}

#[test]
fn charges_a_zip64_footer_before_reading_its_extension() {
    let bytes = with_extra_members(1, Some(vec![0; 320 * 1024].into_boxed_slice()));
    let control = Control::new(Limits::default().with_max_memory(256 * 1024));

    let error = read_scene(Cursor::new(&bytes), Budget::default(), &control).unwrap_err();

    assert_eq!(error.code(), "memory_limit");
    assert_eq!(control.used_bytes(), 0);
}

fn with_xml_comment(length: usize) -> Vec<u8> {
    let comment = format!("<!--{}-->", "x".repeat(length));
    let resources = comment + &object(1, &tetrahedron());
    package_with(
        &[("3D/3dmodel.model", &model(&resources, &items([1])))],
        zip::CompressionMethod::Stored,
    )
}

#[test]
fn charges_xml_token_growth_before_reading_more_of_it() {
    let length = 768 * 1024;
    let bytes = with_xml_comment(length);
    let control = Control::new(Limits::default().with_max_memory(256 * 1024));
    let mut telemetry = Telemetry::default();

    let error = read_scene_observed(
        Cursor::new(&bytes),
        Budget::default(),
        &control,
        &mut telemetry,
    )
    .unwrap_err();

    assert_eq!(error.code(), "memory_limit");
    assert!(telemetry.inflation.inflated_bytes < length as u64);
    assert_eq!(control.used_bytes(), 0);
}

#[test]
fn accepts_a_comment_at_the_xml_token_limit() {
    let bytes = with_xml_comment(MAX_XML_TOKEN_BYTES);

    let scene = read(&bytes).unwrap();

    assert_eq!(scene.triangle_count(), 4);
}

#[test]
fn rejects_an_oversized_xml_token_before_reading_its_end() {
    let length = MAX_XML_TOKEN_BYTES + 1024 * 1024;
    let bytes = with_xml_comment(length);
    let mut telemetry = Telemetry::default();

    let error = read_scene_observed(
        Cursor::new(&bytes),
        Budget::default(),
        &Control::unlimited(),
        &mut telemetry,
    )
    .unwrap_err();

    assert_eq!(error.code(), "invalid_3mf");
    assert!(telemetry.inflation.inflated_bytes < length as u64);
}

#[test]
fn an_expired_deadline_stops_before_reading() {
    let bytes = closed_box_package(2, 10.0);
    let control = Control::new(Limits::default().with_deadline(Instant::now()));
    let error = read_scene(Cursor::new(&bytes), Budget::default(), &control).unwrap_err();
    assert_eq!(
        error,
        ReadError::Interrupted(Interruption::DeadlineExceeded)
    );
    assert_eq!(error.code(), "deadline_exceeded");
}

#[test]
fn a_deadline_interrupts_a_long_read() {
    let bytes = closed_box_package(120, 10.0);
    let control = Control::new(Limits::default().with_timeout(Duration::from_millis(1)));
    let error = read_scene(Cursor::new(&bytes), Budget::default(), &control).unwrap_err();
    assert_eq!(
        error,
        ReadError::Interrupted(Interruption::DeadlineExceeded)
    );
    assert_eq!(control.used_bytes(), 0);
}

#[test]
fn cancellation_from_another_thread_stops_a_read_promptly() {
    let bytes = Arc::new(closed_box_package(120, 10.0));
    let token = CancelToken::new();
    let control_token = token.clone();
    let reader = thread::spawn(move || {
        let control = Control::new(Limits::default().with_cancel(control_token));
        let result = read_scene(Cursor::new(&*bytes), Budget::default(), &control)
            .and_then(|scene| measure(&scene, global(), &control));
        (result.map(|_| ()), control.used_bytes(), Instant::now())
    });
    thread::sleep(Duration::from_millis(5));
    let cancelled_at = Instant::now();
    token.cancel();
    let (result, used, stopped_at) = reader.join().unwrap();
    let error = result.unwrap_err();
    assert_eq!(error, ReadError::Interrupted(Interruption::Cancelled));
    assert_eq!(error.class(), ErrorClass::Cancelled);
    assert_eq!(used, 0);
    assert!(stopped_at.duration_since(cancelled_at) < Duration::from_millis(250));
}

#[test]
fn a_cancelled_measurement_releases_its_memory() {
    let scene = read(&split_box_package(40, 10.0)).unwrap();
    let token = CancelToken::new();
    token.cancel();
    let control = Control::new(Limits::default().with_cancel(token));
    let error = measure(&scene, global(), &control).unwrap_err();
    assert_eq!(error, ReadError::Interrupted(Interruption::Cancelled));
    assert_eq!(control.used_bytes(), 0);
}

#[test]
fn concurrent_operations_match_sequential_ones_exactly() {
    let packages: Vec<Vec<u8>> = vec![
        split_box_package(6, 10.0),
        closed_box_package(6, 25.4),
        opc(&model(&object(1, &tetrahedron()), &items([1, 1]))),
        split_box_package(3, 1e6),
    ];
    let sequential: Vec<_> = packages
        .iter()
        .map(|bytes| {
            let control = Control::unlimited();
            let scene = read_scene(Cursor::new(bytes), Budget::default(), &control).unwrap();
            measure(&scene, global(), &control).unwrap()
        })
        .collect();
    let packages = Arc::new(packages);
    let handles: Vec<_> = (0..16)
        .map(|worker| {
            let packages = Arc::clone(&packages);
            thread::spawn(move || {
                let at = worker % packages.len();
                let control = Control::unlimited();
                let scene =
                    read_scene(Cursor::new(&packages[at]), Budget::default(), &control).unwrap();
                (at, measure(&scene, global(), &control).unwrap())
            })
        })
        .collect();
    for handle in handles {
        let (at, result) = handle.join().unwrap();
        assert_eq!(result, sequential[at]);
    }
}

#[test]
fn one_scene_measured_from_many_threads_gives_one_answer() {
    let scene = Arc::new(read(&split_box_package(10, 10.0)).unwrap());
    let expected = measure(&scene, global(), &Control::unlimited()).unwrap();
    thread::scope(|scope| {
        let handles: Vec<_> = (0..8)
            .map(|_| scope.spawn(|| measure(&scene, global(), &Control::unlimited()).unwrap()))
            .collect();
        for handle in handles {
            assert_eq!(handle.join().unwrap(), expected);
        }
    });
}

#[test]
fn a_moderate_grid_closes_per_resource_and_globally_alike() {
    // 12·60² = 43 200 faces, small enough for debug builds.
    let closed = read(&closed_box_package(60, 33.3)).unwrap();
    let split = read(&split_box_package(60, 33.3)).unwrap();
    let whole = measure(&closed, Topology::PerResource, &Control::unlimited()).unwrap();
    let welded = measure(&split, global(), &Control::unlimited()).unwrap();
    let expected = 33.3f64.powi(3);
    assert!(close(measured(whole.volume), expected));
    assert!(close(measured(welded.volume), expected));
    assert_eq!(whole.dimensions(), welded.dimensions());
    assert_eq!(whole.triangle_count, welded.triangle_count);
}

/// One million faces per scene, read whole and split; release builds only:
/// `cargo test --release -- --ignored`.
#[test]
#[ignore = "large data: run in release with --ignored"]
fn a_million_face_grid_closes_per_resource_and_globally_alike() {
    let k = 289; // 12·289² = 1 002 252 faces
    let control = Control::unlimited();
    let closed = read_scene(
        Cursor::new(closed_box_package(k, 100.0)),
        Budget::default(),
        &control,
    )
    .unwrap();
    let whole = measure(&closed, Topology::PerResource, &control).unwrap();
    drop(closed);
    let split = read_scene(
        Cursor::new(split_box_package(k, 100.0)),
        Budget::default(),
        &control,
    )
    .unwrap();
    let welded = measure(&split, global(), &control).unwrap();
    assert!(close(measured(whole.volume), 1e6));
    assert!(close(measured(welded.volume), 1e6));
    assert_eq!(welded.triangle_count, 1_002_252);
}

/// The analysis ceiling exactly: 2 000 000 placed faces read, measured and
/// welded, and the same scene refused under a budget one face smaller.
#[test]
#[ignore = "large data: run in release with --ignored"]
fn the_analysis_face_ceiling_is_exact_at_two_million_faces() {
    // Four copies of a split 499 392-face box plus 608 tetrahedra.
    let k = 204;
    let sides = gridded_box_sides(k, 50.0);
    let resources: String = sides
        .iter()
        .enumerate()
        .map(|(at, side)| object(at as u32 + 1, side))
        .collect::<String>()
        + &object(7, &tetrahedron());
    let mut build = String::new();
    for copy in 0..4 {
        for id in 1..=6 {
            build.push_str(&format!(
                r#"<item objectid="{id}" transform="1 0 0 0 1 0 0 0 1 {} 0 0"/>"#,
                copy * 100
            ));
        }
    }
    for filler in 0..608 {
        build.push_str(&format!(
            r#"<item objectid="7" transform="1 0 0 0 1 0 0 0 1 0 {} 0"/>"#,
            100 + filler * 40
        ));
    }
    let bytes = opc_stored(&model(&resources, &build));
    let control = Control::unlimited();
    let scene = read_scene(Cursor::new(&bytes), Budget::default(), &control).unwrap();
    assert_eq!(scene.triangle_count(), 2_000_000);
    let measured_scene = measure(&scene, global(), &control).unwrap();
    assert!(close(
        measured(measured_scene.volume),
        4.0 * 125_000.0 + 608.0 * 1000.0
    ));
    let one_less = Budget::new(1_999_999, Budget::default().max_xml_bytes()).unwrap();
    let refused = read_scene(Cursor::new(&bytes), one_less, &Control::unlimited());
    assert_eq!(refused.unwrap_err().code(), "scene_resource_limit");
}

const RELATIONSHIPS_TYPE: &str = r#"<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>"#;
const MODEL_TYPE: &str = r#"<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>"#;

fn with_typed_model(name: &str, content_types: &str) -> Vec<u8> {
    let model = model(&object(1, &tetrahedron()), &items([1]));
    let relationships = RELS.replace("3D/3dmodel.model", name);
    let types = format!(
        r#"<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">{content_types}</Types>"#
    );
    package_with(
        &[
            ("_rels/.rels", &relationships),
            ("[Content_Types].xml", &types),
            (name, &model),
        ],
        zip::CompressionMethod::Deflated,
    )
}

fn with_custom_model(content_types: &str) -> Vec<u8> {
    with_typed_model(
        "3D/primary.CUSTOM",
        &format!("{RELATIONSHIPS_TYPE}{content_types}"),
    )
}

const CUSTOM_DEFAULT: &str = r#"<Default Extension="custom" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>"#;

#[test]
fn locates_a_custom_model_part_through_its_default_content_type() {
    let package = with_custom_model(CUSTOM_DEFAULT);

    let scene = read(&package).unwrap();

    assert_eq!(
        scene.part_name(scene.resources()[0].key()),
        "3D/primary.CUSTOM"
    );
    assert_eq!(scene.triangle_count(), 4);
}

#[test]
fn locates_a_custom_model_through_a_prefixed_escaped_content_types_namespace() {
    let name = "3D/primary.custom";
    let main = model(&object(1, &tetrahedron()), &items([1]));
    let relationships = RELS.replace("3D/3dmodel.model", name);
    let types = format!(
        r#"<t:Types xmlns:t="http://schemas.openxmlformats.org/package/2006/content-typ&#101;s">{RELATIONSHIPS_TYPE}{CUSTOM_DEFAULT}</t:Types>"#
    )
    .replace("<Default ", "<t:Default ");
    let package = package_with(
        &[
            ("_rels/.rels", &relationships),
            ("[Content_Types].xml", &types),
            (name, &main),
        ],
        zip::CompressionMethod::Deflated,
    );

    let scene = read(&package).unwrap();

    assert_eq!(scene.part_name(scene.resources()[0].key()), name);
}

#[test]
fn prioritizes_a_model_content_type_override_over_the_default() {
    let package = with_custom_model(
        r#"<Default Extension="CUSTOM" ContentType="application/octet-stream"/>
        <Override PartName="/3D/primary.CUSTOM" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>"#,
    );

    let scene = read(&package).unwrap();

    assert_eq!(scene.triangle_count(), 4);
}

#[test]
fn refuses_a_custom_model_without_a_matching_content_type() {
    let package = with_custom_model(
        r#"<Override PartName="/3D/other.CUSTOM" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>"#,
    );

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf_relationship");
}

#[test]
fn refuses_a_custom_model_with_a_non_model_override() {
    let package = with_custom_model(&format!(
        r#"{CUSTOM_DEFAULT}<Override PartName="/3D/primary.CUSTOM" ContentType="text/plain"/>"#
    ));

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf_relationship");
}

#[test]
fn refuses_a_duplicate_content_type_for_the_target_extension() {
    let package = with_custom_model(&format!("{CUSTOM_DEFAULT}{CUSTOM_DEFAULT}"));

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf_relationship");
}

#[test]
fn rejects_start_parts_under_an_unrelated_relationship_root() {
    let model = model(&object(1, &tetrahedron()), &items([1]));
    let relationships = RELS.replace("Relationships", "Unrelated");
    let package = package_with(
        &[
            ("_rels/.rels", &relationships),
            ("3D/3dmodel.model", &model),
        ],
        zip::CompressionMethod::Deflated,
    );

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf_relationship");
}

#[test]
fn rejects_a_conventional_model_with_the_wrong_opc_type() {
    let package = with_typed_model(
        "3D/3dmodel.model",
        &format!(
            r#"{RELATIONSHIPS_TYPE}<Default Extension="model" ContentType="application/octet-stream"/>"#
        ),
    );

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf_relationship");
}

#[test]
fn requires_the_relationships_content_type_when_the_manifest_is_present() {
    let package = with_typed_model(
        "3D/3dmodel.model",
        &format!(r#"{MODEL_TYPE}<Default Extension="rels" ContentType="text/plain"/>"#),
    );

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf_relationship");
}

#[test]
fn rejects_duplicate_unrelated_content_type_declarations() {
    let package = with_typed_model(
        "3D/3dmodel.model",
        &format!(
            r#"{RELATIONSHIPS_TYPE}{MODEL_TYPE}<Default Extension="png" ContentType="image/png"/><Default Extension="PNG" ContentType="image/png"/>"#
        ),
    );

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf_relationship");
}

#[test]
fn refuses_content_type_declarations_without_names() {
    for declaration in [
        r#"<Default Extension="" ContentType="image/png"/>"#,
        r#"<Override PartName="" ContentType="image/png"/>"#,
    ] {
        let package = with_typed_model(
            "3D/3dmodel.model",
            &format!("{RELATIONSHIPS_TYPE}{MODEL_TYPE}{declaration}"),
        );

        let error = read(&package).unwrap_err();

        assert_eq!(error.code(), "invalid_3mf_relationship");
    }
}

#[test]
fn rejects_a_3mf_xml_part_declaring_a_non_utf8_encoding() {
    let model = model(&object(1, &tetrahedron()), &items([1])).replace("UTF-8", "ISO-8859-1");

    let error = read(&opc(&model)).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf");
}

#[test]
fn legacy_package_without_a_model_still_has_no_scene() {
    let package = package_with(
        &[("readme.txt", "no model")],
        zip::CompressionMethod::Stored,
    );

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "empty_scene");
}

#[test]
fn rejects_a_triangle_with_repeated_vertex_indices() {
    let (vertices, mut faces) = tetrahedron();
    faces[0] = [0, 0, 1];
    let model = model(&object(1, &(vertices, faces)), &items([1]));

    let error = read(&opc(&model)).unwrap_err();

    assert_eq!(error.code(), "invalid_faces");
}

#[test]
fn rejects_xml_space_on_a_core_model() {
    let model = model(&object(1, &tetrahedron()), &items([1]))
        .replace("<model ", r#"<model xml:space="preserve" "#);

    let error = read(&opc(&model)).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf");
}

fn package_with_relationships(relationships: &str) -> Vec<u8> {
    let model = model(&object(1, &tetrahedron()), &items([1]));
    package_with(
        &[("_rels/.rels", relationships), ("3D/3dmodel.model", &model)],
        zip::CompressionMethod::Deflated,
    )
}

#[test]
fn refuses_invalid_root_relationship_ids() {
    for attribute in [
        "",
        r#"Id="""#,
        r#"Id="8rel""#,
        r#"Id="with space""#,
        r#"Id="prefix:rel""#,
    ] {
        let relationships = RELS.replace(r#"Id="m""#, attribute);
        let package = package_with_relationships(&relationships);

        let error = read(&package).unwrap_err();

        assert_eq!(error.code(), "invalid_3mf_relationship");
    }
}

#[test]
fn refuses_duplicate_ids_across_relationship_types() {
    let relationships = RELS.replace(
        "</Relationships>",
        r#"<Relationship Id="m" Type="urn:custom" Target="/other.bin"/></Relationships>"#,
    );
    let package = package_with_relationships(&relationships);

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf_relationship");
}

#[test]
fn accepts_an_xml_relationship_id_with_unicode_name_characters() {
    let relationships = RELS.replace(r#"Id="m""#, "Id=\"é9\u{301}\"");
    let package = package_with_relationships(&relationships);

    let scene = read(&package).unwrap();

    assert_eq!(scene.triangle_count(), 4);
}

#[test]
fn locates_opc_start_parts_using_ascii_case_insensitive_names() {
    let model = model(&object(1, &tetrahedron()), &items([1]));
    let relationships = RELS.replace("/3D/3dmodel.model", "/3d/Main.MODEL");
    let package = package_with(
        &[("_rels/.rels", &relationships), ("3D/main.model", &model)],
        zip::CompressionMethod::Deflated,
    );

    let scene = read(&package).unwrap();

    assert_eq!(scene.part_name(scene.resources()[0].key()), "3D/main.model");
}

#[test]
fn production_paths_with_different_casing_share_one_mesh_resource() {
    let main = model(
        r#"<object id="9"><components><component p:path="/3D/First.model" objectid="1"/><component p:path="/3d/FIRST.MODEL" objectid="1"/></components></object>"#,
        &items([9]),
    );
    let part = model(&object(1, &tetrahedron()), "");
    let package = package_with(
        &[
            ("_rels/.rels", RELS),
            ("3D/3dmodel.model", &main),
            ("3D/First.model", &part),
        ],
        zip::CompressionMethod::Deflated,
    );

    let scene = read(&package).unwrap();

    assert_eq!(scene.resources().len(), 1);
    assert_eq!(scene.instance_resources(), [0, 0]);
    assert_eq!(scene.triangle_count(), 8);
}

#[test]
fn refuses_opc_parts_whose_names_differ_only_in_ascii_case() {
    let model = model(&object(1, &tetrahedron()), &items([1]));
    let package = package_with(
        &[
            ("_rels/.rels", RELS),
            ("3D/3dmodel.model", &model),
            ("3d/3DMODEL.MODEL", &model),
        ],
        zip::CompressionMethod::Deflated,
    );

    let error = read(&package).unwrap_err();

    assert_eq!(error.code(), "duplicate_archive_entry");
}

#[test]
fn rejects_default_properties_on_component_objects() {
    let material =
        r##"<basematerials id="1"><base name="Blue" displaycolor="#123456"/></basematerials>"##;
    let child = object(2, &tetrahedron());
    for property in [r#"pid="1""#, r#"pid="1" pindex="0""#] {
        let assembly = format!(
            r#"<object id="3" {property}><components><component objectid="2"/></components></object>"#
        );
        let source = model(&format!("{material}{child}{assembly}"), &items([3]));

        let error = read(&opc(&source)).unwrap_err();

        assert_eq!(error.code(), "invalid_3mf");
    }
}

#[test]
fn rejects_an_object_property_index_without_its_group() {
    let resource = object(1, &tetrahedron()).replace("<object ", r#"<object pindex="0" "#);
    let source = model(&resource, &items([1]));

    let error = read(&opc(&source)).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf");
}

#[test]
fn keeps_mesh_geometry_with_a_valid_default_property() {
    let material =
        r##"<basematerials id="1"><base name="Blue" displaycolor="#123456"/></basematerials>"##;
    let resource = object(2, &tetrahedron()).replace("<object ", r#"<object pid="1" pindex="0" "#);
    let source = model(&format!("{material}{resource}"), &items([2]));

    let scene = read(&opc(&source)).unwrap();

    assert_eq!(scene.triangle_count(), 4);
}

#[test]
fn rejects_an_unknown_core_object_type() {
    let resource = object(1, &tetrahedron()).replace(r#"type="model""#, r#"type="unrecognized""#);
    let source = model(&resource, &items([1]));

    let error = read(&opc(&source)).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf");
}

#[test]
fn rejects_direct_or_indirect_build_references_to_other_meshes() {
    let resource = object(1, &tetrahedron()).replace(r#"type="model""#, r#"type="other""#);
    let assembly = r#"<object id="2"><components><component objectid="1"/></components></object>"#;
    for build in [items([1]), items([2])] {
        let source = model(&format!("{resource}{assembly}"), &build);

        let error = read(&opc(&source)).unwrap_err();

        assert_eq!(error.code(), "invalid_3mf");
    }
}

#[test]
fn rejects_build_references_to_other_assemblies() {
    let child = object(1, &tetrahedron());
    let assembly = r#"<object id="2" type="other"><components><component objectid="1"/></components></object>"#;
    let source = model(&format!("{child}{assembly}"), &items([2]));

    let error = read(&opc(&source)).unwrap_err();

    assert_eq!(error.code(), "invalid_3mf");
}

#[test]
fn keeps_an_unused_other_mesh_out_of_the_build() {
    let unused = object(1, &tetrahedron()).replace(r#"type="model""#, r#"type="other""#);
    let source = model(
        &format!("{unused}{}", object(2, &tetrahedron())),
        &items([2]),
    );

    let scene = read(&opc(&source)).unwrap();

    assert_eq!(scene.resources().len(), 1);
    assert_eq!(scene.resources()[0].key().id, 2);
}
