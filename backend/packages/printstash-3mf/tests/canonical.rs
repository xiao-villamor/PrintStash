mod common;

use std::io::{Cursor, Read};

use common::{CORE, PRODUCTION, gridded_box, items, model, model_in, object, opc, tetrahedron};
use printstash_3mf::{
    Budget, CancelToken, Control, ExportError, Interruption, Limits, ObjectType, ReadError, Reason,
    Scene, Topology, Written, export_stl, measure, normalize_3mf, read_scene,
};

fn normalized(bytes: &[u8]) -> Result<(Vec<u8>, Written), ExportError> {
    let mut output = Vec::new();
    let written = normalize_3mf(
        Cursor::new(bytes),
        &mut output,
        Budget::default(),
        &Control::unlimited(),
    )?;
    Ok((output, written))
}

fn read(bytes: &[u8]) -> Scene {
    read_scene(Cursor::new(bytes), Budget::default(), &Control::unlimited()).unwrap()
}

fn entries(bytes: &[u8]) -> Vec<String> {
    let mut archive = zip::ZipArchive::new(Cursor::new(bytes)).unwrap();
    (0..archive.len())
        .map(|index| {
            archive
                .by_index(index)
                .unwrap()
                .name()
                .unwrap()
                .into_owned()
        })
        .collect()
}

fn model_xml(bytes: &[u8]) -> String {
    let mut archive = zip::ZipArchive::new(Cursor::new(bytes)).unwrap();
    let mut xml = String::new();
    archive
        .by_name("3D/3dmodel.model")
        .unwrap()
        .read_to_string(&mut xml)
        .unwrap();
    xml
}

/// A slicer-style project: an assembly of a shared mesh in inches, a mesh
/// in another part, settings and a thumbnail the canonical package drops.
fn project() -> Vec<u8> {
    let part = model_in("inch", &object(7, &tetrahedron()), "");
    let assembly = r#"<object id="3" type="model"><components><component objectid="1" transform="1 0 0 0 1 0 0 0 1 2 0 0"/><component objectid="1" transform="1 0 0 0 1 0 0 0 1 0 3 0"/><component objectid="7" p:path="/3D/Objects/part.model"/></components></object>"#;
    let root = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?><model xmlns="{CORE}" xmlns:p="{PRODUCTION}" unit="inch" requiredextensions="p"><metadata name="Title">Bracket</metadata><resources>{}{assembly}</resources><build><item objectid="3" transform="1 0 0 0 1 0 0 0 1 0 0 1"/><item objectid="1" printable="0"/></build></model>"#,
        object(1, &tetrahedron()),
    );
    common::package_with(
        &[
            ("_rels/.rels", common::RELS),
            ("3D/3dmodel.model", &root),
            ("3D/Objects/part.model", &part),
            (
                "Metadata/project_settings.config",
                "{\"layer_height\": \"0.2\"}",
            ),
            ("Metadata/plate_1.png", "not really a png"),
        ],
        zip::CompressionMethod::Deflated,
    )
}

#[test]
fn a_project_keeps_its_placed_geometry_in_millimetres_and_nothing_else() {
    let source = project();
    let (output, written) = normalized(&source).unwrap();

    assert_eq!(
        entries(&output),
        ["[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"]
    );
    let xml = model_xml(&output);
    assert!(xml.contains(r#"unit="millimeter""#));
    assert!(!xml.contains("Bracket"));
    assert_eq!(
        written,
        Written {
            objects: 2,
            items: 3,
            triangles: 12
        }
    );

    let control = Control::unlimited();
    let before = measure(&read(&source), Topology::PerResource, &control).unwrap();
    let after = measure(&read(&output), Topology::PerResource, &control).unwrap();
    assert_eq!(after.triangle_count, before.triangle_count);
    for axis in 0..3 {
        assert!(common::close(
            after.bounds_min[axis],
            before.bounds_min[axis]
        ));
        assert!(common::close(
            after.bounds_max[axis],
            before.bounds_max[axis]
        ));
    }
    // The shared mesh is written once and placed twice.
    assert_eq!(read(&output).resources().len(), 2);
}

#[test]
fn normalizing_is_deterministic_and_idempotent() {
    let (first, _) = normalized(&project()).unwrap();
    let (second, _) = normalized(&project()).unwrap();
    let (again, _) = normalized(&first).unwrap();

    assert_eq!(first, second);
    assert_eq!(again, first);
}

#[test]
fn object_types_survive_normalizing() {
    let support = object(2, &tetrahedron()).replace(r#"type="model""#, r#"type="support""#);
    let resources = object(1, &tetrahedron()) + &support;
    let (output, _) = normalized(&opc(&model(&resources, &items([1, 2])))).unwrap();

    let types: Vec<ObjectType> = read(&output)
        .resources()
        .iter()
        .map(|resource| resource.object_type())
        .collect();
    assert_eq!(types, [ObjectType::Model, ObjectType::Support]);
}

#[test]
fn mirrored_placements_keep_their_transform() {
    let build = r#"<item objectid="1" transform="-1 0 0 0 1 0 0 0 1 4.5 0 0"/>"#;
    let (output, _) = normalized(&opc(&model(&object(1, &tetrahedron()), build))).unwrap();

    assert!(model_xml(&output).contains(r#"transform="-1 0 0 0 1 0 0 0 1 4.5 0 0""#));
    assert_eq!(read(&output).transforms()[0][0][0], -1.0);
}

#[test]
fn a_build_without_printable_items_is_an_empty_scene() {
    let build = r#"<item objectid="1" printable="0"/>"#;

    let result = normalized(&opc(&model(&object(1, &tetrahedron()), build)));

    assert!(matches!(
        result,
        Err(ExportError::Limit(ReadError::Rejected(Reason::EmptyScene)))
    ));
}

#[test]
fn reader_refusals_pass_through() {
    let unknown = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?><model xmlns="{CORE}" xmlns:x="urn:example:unknown" unit="millimeter" requiredextensions="x"><resources>{}</resources><build>{}</build></model>"#,
        object(1, &tetrahedron()),
        items([1]),
    );

    assert!(matches!(
        normalized(&opc(&unknown)),
        Err(ExportError::Limit(ReadError::UnsupportedCapability(_)))
    ));
    assert!(matches!(
        normalized(b"not a zip"),
        Err(ExportError::Limit(ReadError::Rejected(_)))
    ));
}

#[test]
fn the_model_xml_ceiling_bounds_the_output() {
    let source = opc(&model(&object(1, &gridded_box(4, 10.0)), &items([1])));
    let mut output = Vec::new();

    let result = normalize_3mf(
        Cursor::new(&source),
        &mut output,
        Budget::new(1_000, 2_000).unwrap(),
        &Control::unlimited(),
    );

    assert!(matches!(
        result,
        Err(ExportError::Limit(ReadError::Rejected(
            Reason::ArchiveResourceLimit
        )))
    ));
}

#[test]
fn cancellation_interrupts_normalizing() {
    let token = CancelToken::new();
    token.cancel();
    let control = Control::new(Limits::default().with_cancel(token));
    let mut output = Vec::new();

    let result = normalize_3mf(
        Cursor::new(project()),
        &mut output,
        Budget::default(),
        &control,
    );

    assert!(matches!(
        result,
        Err(ExportError::Limit(ReadError::Interrupted(
            Interruption::Cancelled
        )))
    ));
}

/// A binary STL of `surface`, facet by facet.
fn binary_stl((vertices, triangles): &(Vec<[f64; 3]>, Vec<[u32; 3]>)) -> Vec<u8> {
    let mut payload = vec![0; 80];
    payload.extend_from_slice(&(triangles.len() as u32).to_le_bytes());
    for face in triangles {
        payload.extend_from_slice(&[0; 12]);
        for index in face {
            for axis in vertices[*index as usize] {
                payload.extend_from_slice(&(axis as f32).to_le_bytes());
            }
        }
        payload.extend_from_slice(&[0; 2]);
    }
    payload
}

#[test]
fn a_binary_stl_shrinks_and_keeps_its_float32_coordinates() {
    let (vertices, triangles) = gridded_box(40, 12.345);
    let source = binary_stl(&(vertices.clone(), triangles));
    let mut output = Vec::new();

    export_stl(
        &source,
        &mut output,
        Budget::default(),
        &Control::unlimited(),
    )
    .unwrap();

    assert!(
        output.len() * 3 < source.len(),
        "{} of {} bytes",
        output.len(),
        source.len()
    );
    let scene = read(&output);
    let [resource] = scene.resources() else {
        panic!("one mesh");
    };
    // Every corner reads back as the float32 the STL stored.
    let stored: std::collections::HashSet<[u32; 3]> = vertices
        .iter()
        .map(|vertex| vertex.map(|axis| (axis as f32).to_bits()))
        .collect();
    for vertex in resource.vertices() {
        assert!(stored.contains(&vertex.map(|axis| (axis as f32).to_bits())));
    }
    assert_eq!(resource.vertices().len(), stored.len());
}
