//! Deterministic package builders shared by the integration tests.
//!
//! Packages are built in memory, so tests read them through the same
//! `Read + Seek` entry point a cloud caller would use, and run concurrently
//! without temporary files.

#![allow(dead_code)]

use std::collections::HashMap;
use std::fmt::Write as _;
use std::io::{Cursor, Write};

use zip::CompressionMethod;
use zip::write::SimpleFileOptions;

pub const CORE: &str = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02";
pub const PRODUCTION: &str = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06";
pub const RELS: &str = r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="m" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" Target="/3D/3dmodel.model"/></Relationships>"#;

pub type Surface = (Vec<[f64; 3]>, Vec<[u32; 3]>);

/// The 10 × 20 × 30 tetrahedron whose volume is 1000 mm³.
pub fn tetrahedron() -> Surface {
    (
        vec![
            [0.0, 0.0, 0.0],
            [10.0, 0.0, 0.0],
            [1.0, 20.0, 0.0],
            [2.0, 3.0, 30.0],
        ],
        vec![[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]],
    )
}

/// The surface of the box `[0, k]³` scaled by `size / k`, every side split
/// into `k × k` quads, as one indexed surface per side. Each side alone is
/// open; together they close exactly. Volume is `size³`, 12k² triangles.
pub fn gridded_box_sides(k: u32, size: f64) -> Vec<Surface> {
    // `i · size / k` is exact at both ends, so sides meet bit for bit.
    let at_step = |i: u32| f64::from(i) * size / f64::from(k);
    // (normal axis, at k?, the two in-plane axes ordered for outward winding)
    let sides = [
        (0, false, 2, 1),
        (0, true, 1, 2),
        (1, false, 0, 2),
        (1, true, 2, 0),
        (2, false, 1, 0),
        (2, true, 0, 1),
    ];
    sides
        .iter()
        .map(|&(normal, far, u, v)| {
            let mut vertices = Vec::with_capacity(((k + 1) * (k + 1)) as usize);
            for i in 0..=k {
                for j in 0..=k {
                    let mut point = [0.0; 3];
                    point[normal] = if far { size } else { 0.0 };
                    point[u] = at_step(i);
                    point[v] = at_step(j);
                    vertices.push(point);
                }
            }
            let at = |i: u32, j: u32| i * (k + 1) + j;
            let mut triangles = Vec::with_capacity((2 * k * k) as usize);
            for i in 0..k {
                for j in 0..k {
                    triangles.push([at(i, j), at(i + 1, j), at(i + 1, j + 1)]);
                    triangles.push([at(i, j), at(i + 1, j + 1), at(i, j + 1)]);
                }
            }
            (vertices, triangles)
        })
        .collect()
}

/// The sides of [`gridded_box_sides`] welded into one closed surface.
pub fn gridded_box(k: u32, size: f64) -> Surface {
    let mut index: HashMap<[u64; 3], u32> = HashMap::new();
    let mut vertices = Vec::new();
    let mut triangles = Vec::new();
    for (side_vertices, side_triangles) in gridded_box_sides(k, size) {
        let remap: Vec<u32> = side_vertices
            .iter()
            .map(|point| {
                *index.entry(point.map(f64::to_bits)).or_insert_with(|| {
                    vertices.push(*point);
                    vertices.len() as u32 - 1
                })
            })
            .collect();
        triangles.extend(
            side_triangles
                .iter()
                .map(|triangle| triangle.map(|corner| remap[corner as usize])),
        );
    }
    (vertices, triangles)
}

pub fn object(id: u32, (vertices, triangles): &Surface) -> String {
    let mut xml = String::with_capacity(vertices.len() * 48 + triangles.len() * 40 + 64);
    write!(xml, r#"<object id="{id}" type="model"><mesh><vertices>"#).unwrap();
    for [x, y, z] in vertices {
        write!(xml, r#"<vertex x="{x}" y="{y}" z="{z}"/>"#).unwrap();
    }
    xml.push_str("</vertices><triangles>");
    for [a, b, c] in triangles {
        write!(xml, r#"<triangle v1="{a}" v2="{b}" v3="{c}"/>"#).unwrap();
    }
    xml.push_str("</triangles></mesh></object>");
    xml
}

pub fn model(resources: &str, build: &str) -> String {
    model_in("millimeter", resources, build)
}

pub fn model_in(unit: &str, resources: &str, build: &str) -> String {
    format!(
        r#"<?xml version="1.0" encoding="UTF-8"?><model xmlns="{CORE}" xmlns:p="{PRODUCTION}" unit="{unit}" requiredextensions="p"><resources>{resources}</resources><build>{build}</build></model>"#
    )
}

/// Build items placing each id once, untransformed.
pub fn items(ids: impl IntoIterator<Item = u32>) -> String {
    ids.into_iter()
        .map(|id| format!(r#"<item objectid="{id}"/>"#))
        .collect()
}

pub fn package_with(entries: &[(&str, &str)], method: CompressionMethod) -> Vec<u8> {
    let mut writer = zip::ZipWriter::new(Cursor::new(Vec::new()));
    for (name, body) in entries {
        writer
            .start_file(
                *name,
                SimpleFileOptions::default()
                    .compression_method(method)
                    .last_modified_time(zip::DateTime::default()),
            )
            .unwrap();
        writer.write_all(body.as_bytes()).unwrap();
    }
    writer.finish().unwrap().into_inner()
}

/// An OPC package whose root model is `model`, deflated.
pub fn opc(model: &str) -> Vec<u8> {
    package_with(
        &[("_rels/.rels", RELS), ("3D/3dmodel.model", model)],
        CompressionMethod::Deflated,
    )
}

/// An OPC package stored without compression, for large fixtures whose
/// deflate would dominate a debug test run.
pub fn opc_stored(model: &str) -> Vec<u8> {
    package_with(
        &[("_rels/.rels", RELS), ("3D/3dmodel.model", model)],
        CompressionMethod::Stored,
    )
}

/// One closed gridded box in one object: `12k²` faces.
pub fn closed_box_package(k: u32, size: f64) -> Vec<u8> {
    opc_stored(&model(&object(1, &gridded_box(k, size)), &items([1])))
}

/// The same box as six open objects that close only together.
pub fn split_box_package(k: u32, size: f64) -> Vec<u8> {
    let sides = gridded_box_sides(k, size);
    let resources: String = sides
        .iter()
        .enumerate()
        .map(|(at, side)| object(at as u32 + 1, side))
        .collect();
    opc_stored(&model(&resources, &items(1..=6)))
}

pub fn close(a: f64, b: f64) -> bool {
    (a - b).abs() <= 1e-7 || (a - b).abs() <= 1e-7 * a.abs().max(b.abs())
}
