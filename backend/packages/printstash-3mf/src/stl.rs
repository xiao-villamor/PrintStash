//! Package an STL triangle surface as a canonical, compressed 3MF Core mesh.

use std::collections::HashMap;
use std::io::Write;
use std::str::SplitAsciiWhitespace;

use crate::canonical::{Coordinates, ExportError, Result, Written, write_scene};
use crate::contract::MAX_ARCHIVE_BYTES;
use crate::measure::resource_integral;
use crate::scene::{ObjectType, single_mesh};
use crate::topology::{Closure, Edges};
use crate::{Budget, Control, Interruption, ReadError, Reason, Scene};

type Facet = [[f64; 3]; 3];
const INVALID: ExportError = ExportError::InvalidStl;

enum Stl<'a> {
    Binary(&'a [u8]),
    Ascii(&'a str),
}

impl<'a> Stl<'a> {
    fn parse(source: &'a [u8]) -> Result<Self> {
        // Binary exporters may put "solid" in their 80-byte header.
        if let Some(count) = source.get(80..84) {
            let count = u32::from_le_bytes(count.try_into().expect("four count bytes"));
            if source.len() as u64 == 84 + 50 * u64::from(count) {
                return Ok(Self::Binary(&source[84..]));
            }
        }
        let text = std::str::from_utf8(source)
            .map_err(|_| INVALID)?
            .trim_ascii();
        let (header, remaining) = text.split_once('\n').ok_or(INVALID)?;
        let (body, footer) = remaining.rsplit_once('\n').ok_or(INVALID)?;
        if header.split_ascii_whitespace().next() != Some("solid")
            || footer.split_ascii_whitespace().next() != Some("endsolid")
        {
            return Err(INVALID);
        }
        Ok(Self::Ascii(body))
    }

    fn for_each(&self, mut visit: impl FnMut(Facet) -> Result<()>) -> Result<()> {
        match self {
            Self::Binary(records) => {
                for record in records.as_chunks::<50>().0 {
                    let facet = std::array::from_fn(|corner| {
                        std::array::from_fn(|axis| {
                            let at = 12 + corner * 12 + axis * 4;
                            f64::from(f32::from_le_bytes(
                                record[at..at + 4]
                                    .try_into()
                                    .expect("four coordinate bytes"),
                            ))
                        })
                    });
                    visit(facet)?;
                }
            }
            Self::Ascii(body) => {
                let mut tokens = body.split_ascii_whitespace();
                while let Some(first) = tokens.next() {
                    if first != "facet" {
                        return Err(INVALID);
                    }
                    keyword(&mut tokens, "normal")?;
                    point(&mut tokens)?;
                    keyword(&mut tokens, "outer")?;
                    keyword(&mut tokens, "loop")?;
                    let mut facet = [[0.0; 3]; 3];
                    for corner in &mut facet {
                        keyword(&mut tokens, "vertex")?;
                        *corner = point(&mut tokens)?;
                    }
                    keyword(&mut tokens, "endloop")?;
                    keyword(&mut tokens, "endfacet")?;
                    visit(facet)?;
                }
            }
        }
        Ok(())
    }
}

fn keyword(tokens: &mut SplitAsciiWhitespace<'_>, expected: &str) -> Result<()> {
    (tokens.next() == Some(expected))
        .then_some(())
        .ok_or(INVALID)
}

fn point(tokens: &mut SplitAsciiWhitespace<'_>) -> Result<[f64; 3]> {
    let mut point = [0.0; 3];
    for axis in &mut point {
        *axis = tokens.next().ok_or(INVALID)?.parse().map_err(|_| INVALID)?;
    }
    Ok(point)
}

/// Write an OPC 3MF package with one indexed mesh in millimetres. STL has
/// implicit units, so its XYZ values are interpreted as millimetres. Equal
/// finite positions share an index, preserving every facet's winding and order.
/// Facets whose corners coincide enclose no area and are left out.
/// Closed, consistently oriented meshes with positive volume are emitted as
/// model objects; other meshes are surfaces. Source normals and binary
/// per-facet attributes are ignored. Binary coordinates keep their float32
/// values exactly; see [`Coordinates`].
///
/// Input is borrowed. The caller owns the output sink and should discard its
/// bytes if the operation fails. Compression and I/O stream to the sink.
pub fn export_stl(
    source: &[u8],
    output: impl Write,
    budget: Budget,
    control: &Control,
) -> Result<Written> {
    let (vertices, faces, coordinates) = indexed(source, budget, control)?;
    let _vertices = control.charge_for::<[f64; 3]>(vertices.len())?;
    let _faces = control.charge_for::<[u32; 3]>(faces.len())?;
    let is_model = if faces.len() < 4 {
        false
    } else {
        let edges = Edges::new(&faces, control)?;
        edges.closure() == Closure::Closed
            && matches!(resource_integral(&vertices, &faces, &edges, control)?, Ok((value, _)) if value > 0.0)
    };
    let object_type = if is_model {
        ObjectType::Model
    } else {
        ObjectType::Surface
    };
    let scene = single_mesh(object_type, vertices, faces);
    write_scene(&scene, coordinates, output, budget, control)
}

/// Read an STL as a scene of one mesh placed once, with the precision its
/// coordinates were stored in. An STL declares no object type, so the mesh is
/// a `model` whether or not it closes; [`export_stl`] tells the two apart.
pub fn read_stl(source: &[u8], budget: Budget, control: &Control) -> Result<(Scene, Coordinates)> {
    let (vertices, faces, coordinates) = indexed(source, budget, control)?;
    Ok((single_mesh(ObjectType::Model, vertices, faces), coordinates))
}

type Indexed = (Vec<[f64; 3]>, Vec<[u32; 3]>, Coordinates);

fn indexed(source: &[u8], budget: Budget, control: &Control) -> Result<Indexed> {
    control.check()?;
    if source.len() as u64 > MAX_ARCHIVE_BYTES {
        return Err(ReadError::from(Reason::ArchiveResourceLimit).into());
    }
    let stl = Stl::parse(source)?;
    let mut count = 0;
    stl.for_each(|facet| {
        control.tick()?;
        count += 1;
        if count > budget.max_faces() {
            return Err(ReadError::from(Reason::ResourceLimit).into());
        }
        if !facet.iter().flatten().all(|v| v.is_finite()) {
            return Err(INVALID);
        }
        Ok(())
    })?;
    if count == 0 {
        return Err(INVALID);
    }

    // The upper bound is three unique positions per facet. For the hash
    // table, include the load factor, power-of-two bucket rounding and
    // control bytes as well as storage for the actual key and index.
    let max_vertices = 3 * count;
    let _vertices = control.charge_for::<[f64; 3]>(max_vertices)?;
    let _faces = control.charge_for::<[u32; 3]>(count)?;
    let map_bytes = ((max_vertices * 8).div_ceil(7).max(4)).next_power_of_two() * 33 + 64;
    let map_memory = control.charge(map_bytes)?;
    let allocation = |_| ReadError::from(Interruption::MemoryLimit);
    let mut index = HashMap::new();
    index.try_reserve(max_vertices).map_err(allocation)?;
    let mut vertices = Vec::new();
    let mut faces = Vec::new();
    vertices
        .try_reserve_exact(max_vertices)
        .map_err(|_| ReadError::from(Interruption::MemoryLimit))?;
    faces
        .try_reserve_exact(count)
        .map_err(|_| ReadError::from(Interruption::MemoryLimit))?;
    stl.for_each(|facet| {
        control.tick()?;
        // Positive and negative zero are one position.
        let keys = facet.map(|point| point.map(|p| if p == 0.0 { 0 } else { p.to_bits() }));
        let [a, b, c] = keys;
        if a == b || b == c || a == c {
            // Corners that coincide enclose no area, and Core forbids a
            // triangle that repeats an index: the facet carries nothing.
            return Ok(());
        }
        faces.push(std::array::from_fn(|corner| {
            *index.entry(keys[corner]).or_insert_with(|| {
                let id = vertices.len() as u32;
                vertices.push(facet[corner]);
                id
            })
        }));
        Ok(())
    })?;
    if faces.is_empty() {
        return Err(INVALID);
    }
    drop(index);
    drop(map_memory);
    vertices.shrink_to_fit();
    control.check()?;
    let coordinates = match stl {
        Stl::Binary(_) => Coordinates::Float32,
        Stl::Ascii(_) => Coordinates::Float64,
    };
    Ok((vertices, faces, coordinates))
}
