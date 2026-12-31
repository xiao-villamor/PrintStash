mod common;

use std::io::Cursor;

use common::tetrahedron;
use printstash_3mf::{
    Budget, CancelToken, Control, ExportError, Interruption, Limits, ReadError, Reason, export_stl,
    read_scene,
};

fn binary() -> Vec<u8> {
    let (vertices, faces) = tetrahedron();
    let mut payload = vec![0; 80];
    payload[..13].copy_from_slice(b"solid fixture");
    payload.extend_from_slice(&(faces.len() as u32).to_le_bytes());
    for face in faces {
        payload.extend_from_slice(&[0; 12]);
        for index in face {
            for axis in vertices[index as usize] {
                payload.extend_from_slice(&(axis as f32).to_le_bytes());
            }
        }
        payload.extend_from_slice(&[0; 2]);
    }
    payload
}

const ASCII: &str = "solid tetrahedron
facet normal 0 0 -1
outer loop
vertex 0 0 0
vertex 1 20 0
vertex 10 0 0
endloop
endfacet
facet normal 0 -1 0
outer loop
vertex 0 0 0
vertex 10 0 0
vertex 2 3 30
endloop
endfacet
facet normal -1 0 0
outer loop
vertex 0 0 0
vertex 2 3 30
vertex 1 20 0
endloop
endfacet
facet normal 1 1 1
outer loop
vertex 10 0 0
vertex 1 20 0
vertex 2 3 30
endloop
endfacet
endsolid tetrahedron
";

fn package(input: &[u8], budget: Budget, control: &Control) -> Result<Vec<u8>, ExportError> {
    let mut output = Cursor::new(Vec::new());
    export_stl(input, &mut output, budget, control)?;
    Ok(output.into_inner())
}

#[test]
fn stl_formats_export_the_same_indexed_oriented_tetrahedron() {
    let (vertices, faces) = tetrahedron();
    let expected = faces
        .into_iter()
        .map(|face| face.map(|i| vertices[i as usize]))
        .collect::<Vec<_>>();
    for input in [ASCII.as_bytes(), &binary()] {
        let control = Control::unlimited();
        let data = package(input, Budget::default(), &control).unwrap();
        let scene = read_scene(Cursor::new(&data), Budget::default(), &control).unwrap();
        let [resource] = scene.resources() else {
            panic!("expected exactly one mesh");
        };
        assert_eq!(resource.vertices().len(), 4);
        let actual = resource
            .triangles()
            .iter()
            .map(|face| face.map(|i| resource.vertices()[i as usize]))
            .collect::<Vec<_>>();
        assert_eq!(actual, expected);
        let archive = zip::ZipArchive::new(Cursor::new(data)).unwrap();
        assert_eq!(archive.len(), 3);
    }
}

#[test]
fn truncated_stl_yields_no_output() {
    let data = binary();
    let mut output = Cursor::new(Vec::new());
    let control = Control::unlimited();
    for input in [
        &data[..data.len() - 1],
        b"solid broken\nfacet normal 0 0 0\nendsolid",
    ] {
        assert!(matches!(
            export_stl(input, &mut output, Budget::default(), &control),
            Err(ExportError::InvalidStl),
        ));
        assert!(output.get_ref().is_empty());
    }
}

#[test]
fn rejects_nonfinite_stl_coordinates() {
    let mut data = binary();
    data[96..100].copy_from_slice(&f32::INFINITY.to_le_bytes());
    let text = ASCII.replacen("vertex 0 0 0", "vertex NaN 0 0", 1);
    for input in [&data, text.as_bytes()] {
        assert!(matches!(
            package(input, Budget::default(), &Control::unlimited()),
            Err(ExportError::InvalidStl),
        ));
    }
}

#[test]
fn stl_export_honors_the_inclusive_face_budget() {
    let control = Control::unlimited();
    for input in [ASCII.as_bytes(), &binary()] {
        assert!(package(input, Budget::new(4, 4096).unwrap(), &control).is_ok());
        assert!(matches!(
            package(input, Budget::new(3, 4096).unwrap(), &control),
            Err(ExportError::Limit(ReadError::Rejected(
                Reason::ResourceLimit
            ))),
        ));
    }
}

#[test]
fn stl_export_honors_the_model_xml_budget() {
    assert!(matches!(
        package(
            ASCII.as_bytes(),
            Budget::new(4, 128).unwrap(),
            &Control::unlimited()
        ),
        Err(ExportError::Limit(ReadError::Rejected(
            Reason::ArchiveResourceLimit
        ))),
    ));
}

#[test]
fn stl_export_honors_the_memory_ceiling() {
    let control = Control::new(Limits::default().with_max_memory(0));
    assert!(matches!(
        package(ASCII.as_bytes(), Budget::default(), &control),
        Err(ExportError::Limit(ReadError::Interrupted(
            Interruption::MemoryLimit
        ))),
    ));
    assert_eq!(control.used_bytes(), 0);
}

#[test]
fn stl_export_honors_cancellation() {
    let token = CancelToken::new();
    token.cancel();
    let control = Control::new(Limits::default().with_cancel(token));
    assert!(matches!(
        package(ASCII.as_bytes(), Budget::default(), &control),
        Err(ExportError::Limit(ReadError::Interrupted(
            Interruption::Cancelled
        ))),
    ));
}

#[test]
fn the_cli_writes_a_readable_3mf_to_stdout() {
    let path =
        std::env::temp_dir().join(format!("printstash-3mf-export-{}.stl", std::process::id()));
    std::fs::write(&path, ASCII).unwrap();
    let output = std::process::Command::new(env!("CARGO_BIN_EXE_printstash-3mf"))
        .arg("stl-to-3mf")
        .arg(&path)
        .output()
        .unwrap();
    std::fs::remove_file(path).unwrap();

    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let scene = read_scene(
        Cursor::new(output.stdout),
        Budget::default(),
        &Control::unlimited(),
    )
    .unwrap();
    assert_eq!(scene.triangle_count(), 4);
}

#[test]
fn leaves_out_facets_whose_corners_coincide() {
    let extra = "facet normal 0 0 0\nouter loop\nvertex 0 0 0\nvertex -0 0 0\nvertex 7 7 7\nendloop\nendfacet\nendsolid";
    let payload = ASCII.replacen("endsolid", extra, 1);
    let control = Control::unlimited();

    let data = package(payload.as_bytes(), Budget::default(), &control).unwrap();

    let scene = read_scene(Cursor::new(&data), Budget::default(), &control).unwrap();
    let [resource] = scene.resources() else {
        panic!("expected exactly one mesh");
    };
    assert_eq!(resource.triangles().len(), 4);
    // The dropped facet's own corner is not written either.
    assert_eq!(resource.vertices().len(), 4);
}

#[test]
fn an_stl_of_only_coincident_corners_is_invalid() {
    let payload = "solid flat\nfacet normal 0 0 0\nouter loop\nvertex 1 1 1\nvertex 1 1 1\nvertex 2 2 2\nendloop\nendfacet\nendsolid flat\n";
    let mut output = Cursor::new(Vec::new());

    let result = export_stl(
        payload.as_bytes(),
        &mut output,
        Budget::default(),
        &Control::unlimited(),
    );

    assert!(matches!(result, Err(ExportError::InvalidStl)));
    assert!(output.into_inner().is_empty());
}

fn model_xml(data: Vec<u8>) -> String {
    use std::io::Read;
    let mut archive = zip::ZipArchive::new(Cursor::new(data)).unwrap();
    let mut contents = String::new();
    archive
        .by_name("3D/3dmodel.model")
        .unwrap()
        .read_to_string(&mut contents)
        .unwrap();
    contents
}

#[test]
fn an_open_stl_exports_a_surface_object() {
    let source = b"solid open\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid open\n";

    let xml = model_xml(package(source, Budget::default(), &Control::unlimited()).unwrap());

    assert!(xml.contains(r#"<object id="1" type="surface">"#));
}

#[test]
fn a_closed_outward_wound_stl_exports_a_model_object() {
    let source = binary();

    let xml = model_xml(package(&source, Budget::default(), &Control::unlimited()).unwrap());

    assert!(xml.contains(r#"<object id="1" type="model">"#));
}

#[test]
fn an_inward_wound_stl_exports_a_surface_object() {
    let mut source = binary();
    for record in source[84..].as_chunks_mut::<50>().0 {
        let first = record[12..24].to_vec();
        record.copy_within(24..36, 12);
        record[24..36].copy_from_slice(&first);
    }

    let xml = model_xml(package(&source, Budget::default(), &Control::unlimited()).unwrap());

    assert!(xml.contains(r#"<object id="1" type="surface">"#));
}
