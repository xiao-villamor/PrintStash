mod common;

use std::io::{Cursor, Read};

use common::{model, object, opc, tetrahedron};
use printstash_3mf::{
    Affine, ArrangedPart, Budget, Control, Coordinates, ErrorClass, ExportError, Limits,
    Measurement, PartName, Reason, Scene, Topology, Written, bounds, measure, read_scene, read_stl,
    write_arranged,
};

fn at(x: f64, y: f64) -> Affine {
    [[1.0, 0.0, 0.0, x], [0.0, 1.0, 0.0, y], [0.0, 0.0, 1.0, 0.0]]
}

fn part(name: &str, copies: &[Affine]) -> ArrangedPart {
    ArrangedPart {
        name: PartName::new(name).unwrap(),
        copies: copies.to_vec(),
    }
}

/// One open triangle, whose coordinates need the full float32 precision.
fn open_stl() -> Vec<u8> {
    let mut bytes = vec![0; 80];
    bytes.extend(1_u32.to_le_bytes());
    bytes.extend([0; 12]);
    for value in [0.1_f32, 0.0, 0.0, 10.3, 0.0, 0.0, 0.1, 7.7, 2.5] {
        bytes.extend(value.to_le_bytes());
    }
    bytes.extend([0; 2]);
    bytes
}

fn stl_scene() -> (Scene, Coordinates) {
    read_stl(&open_stl(), Budget::default(), &Control::unlimited()).unwrap()
}

/// A source that places one mesh twice, as a slicer project does.
fn assembly_scene() -> (Scene, Coordinates) {
    let source = opc(&model(
        &object(1, &tetrahedron()),
        r#"<item objectid="1"/><item objectid="1" transform="1 0 0 0 1 0 0 0 1 40 0 0"/>"#,
    ));
    let scene = read_scene(
        Cursor::new(source),
        Budget::default(),
        &Control::unlimited(),
    )
    .unwrap();
    (scene, Coordinates::Float64)
}

fn written(
    parts: &[ArrangedPart],
    read: impl FnMut(usize) -> Result<(Scene, Coordinates), ExportError>,
) -> (Vec<u8>, Written) {
    let mut output = Vec::new();
    let written = write_arranged(
        parts,
        read,
        &mut output,
        Budget::default(),
        &Control::unlimited(),
    )
    .unwrap();
    (output, written)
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

fn measured(scene: &Scene) -> Measurement {
    measure(scene, Topology::PerResource, &Control::unlimited()).unwrap()
}

#[test]
fn copies_are_build_items_of_one_named_object() {
    let (package, written) = written(
        &[part(
            "Leg <A>",
            &[at(0.0, 0.0), at(20.0, 0.0), at(0.0, 30.0)],
        )],
        |_| Ok(stl_scene()),
    );

    let xml = model_xml(&package);
    assert_eq!(xml.matches("<mesh>").count(), 1);
    assert!(xml.contains(r#"<object id="1" type="model" name="Leg &lt;A&gt;"><mesh>"#));
    assert_eq!(xml.matches(r#"<item objectid="1""#).count(), 3);
    assert_eq!(
        written,
        Written {
            objects: 1,
            items: 3,
            triangles: 3
        }
    );
}

#[test]
fn a_source_with_several_placements_stays_one_object() {
    let (package, _) = written(&[part("Pair", &[at(5.0, 6.0)])], |_| Ok(assembly_scene()));

    let xml = model_xml(&package);
    assert!(xml.contains(r#"<object id="2" type="model" name="Pair"><components>"#));
    assert_eq!(xml.matches("<item ").count(), 1);
    let read = read_scene(
        Cursor::new(&package),
        Budget::default(),
        &Control::unlimited(),
    )
    .unwrap();
    let (before, after) = (measured(&assembly_scene().0), measured(&read));
    assert_eq!(after.dimensions(), before.dimensions());
    assert_eq!(after.bounds_min, [5.0, 6.0, 0.0]);
}

#[test]
fn coordinates_keep_the_precision_of_their_source() {
    let (package, _) = written(&[part("Open", &[at(0.0, 0.0)])], |_| Ok(stl_scene()));

    let read = read_scene(
        Cursor::new(&package),
        Budget::default(),
        &Control::unlimited(),
    )
    .unwrap();
    let singles = |scene: &Scene| {
        scene.resources()[0]
            .vertices()
            .iter()
            .flatten()
            .map(|&value| value as f32)
            .collect::<Vec<_>>()
    };
    assert_eq!(singles(&read), singles(&stl_scene().0));
}

#[test]
fn every_part_is_read_once_and_in_order() {
    let mut order = Vec::new();
    let parts = [
        part("A", &[at(0.0, 0.0), at(50.0, 0.0)]),
        part("B", &[at(0.0, 50.0)]),
    ];
    written(&parts, |index| {
        order.push(index);
        Ok(stl_scene())
    });

    assert_eq!(order, [0, 1]);
}

#[test]
fn a_singular_copy_is_refused_before_anything_is_read() {
    let mut flat = at(0.0, 0.0);
    flat[2] = [0.0; 4];
    let refused = write_arranged(
        &[part("Flat", &[flat])],
        |_| unreachable!("a refused arrangement reads nothing"),
        Vec::new(),
        Budget::default(),
        &Control::unlimited(),
    );

    assert!(matches!(
        refused,
        Err(ExportError::Limit(error)) if error == Reason::DegenerateTransform.into()
    ));
}

#[test]
fn the_xml_ceiling_covers_all_the_parts_together() {
    let parts = [part("A", &[at(0.0, 0.0)]), part("B", &[at(0.0, 0.0)])];
    let one = model_xml(&written(&parts[..1], |_| Ok(stl_scene())).0).len() as u64;
    let refused = write_arranged(
        &parts,
        |_| Ok(stl_scene()),
        Vec::new(),
        Budget::new(1000, one).unwrap(),
        &Control::unlimited(),
    );

    assert!(matches!(
        refused,
        Err(ExportError::Limit(error)) if error == Reason::ArchiveResourceLimit.into()
    ));
}

#[test]
fn memory_is_charged_per_part_not_for_all_of_them() {
    let footprint = stl_scene().0.footprint_bytes();
    let control = Control::new(Limits::default().with_max_memory(footprint));
    let parts = [part("A", &[at(0.0, 0.0)]), part("B", &[at(0.0, 0.0)])];
    let accepted = write_arranged(
        &parts,
        |_| Ok(stl_scene()),
        Vec::new(),
        Budget::default(),
        &control,
    );
    assert!(accepted.is_ok());

    let control = Control::new(Limits::default().with_max_memory(footprint - 1));
    let refused = write_arranged(
        &parts,
        |_| Ok(stl_scene()),
        Vec::new(),
        Budget::default(),
        &control,
    );
    assert!(matches!(
        refused,
        Err(ExportError::Limit(error)) if error.class() == ErrorClass::Budget
    ));
}

#[test]
fn bounds_are_those_of_the_full_measurement() {
    for scene in [stl_scene().0, assembly_scene().0] {
        let full = measured(&scene);
        assert_eq!(
            bounds(&scene, &Control::unlimited()).unwrap(),
            (full.bounds_min, full.bounds_max)
        );
    }
}
