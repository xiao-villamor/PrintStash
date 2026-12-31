//! Write several named parts, each placed any number of times, as one package.
//!
//! The package is a Core document like the canonical one: one model part in
//! millimetres and nothing from a slicer. Each part is one named object and
//! each copy one build item of that object, so a slicer lists the parts by
//! name and shares their meshes. A part whose source places several meshes is
//! an object of components over unnamed mesh objects.
//!
//! Every object is a `model`. Slicers leave out objects of the other types,
//! so a part whose mesh is not closed would otherwise disappear from the file
//! it was exported to.

use std::fmt::Write as _;
use std::io::Write;

use crate::canonical::{Result, open_model, open_package};
use crate::scene::{Affine, IDENTITY, validate_transform};
use crate::{Budget, Control, Coordinates, Scene, Written};

/// An object name, escaped for the attribute that carries it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PartName(String);

impl PartName {
    /// `None` for an empty name or one with a character that XML cannot
    /// carry, or would not give back unchanged, in an attribute.
    pub fn new(name: &str) -> Option<Self> {
        if name.is_empty() {
            return None;
        }
        let mut escaped = String::with_capacity(name.len());
        for character in name.chars() {
            match character {
                '&' => escaped.push_str("&amp;"),
                '<' => escaped.push_str("&lt;"),
                '>' => escaped.push_str("&gt;"),
                '"' => escaped.push_str("&quot;"),
                '\u{FFFE}' | '\u{FFFF}' => return None,
                other if other.is_control() => return None,
                other => escaped.push(other),
            }
        }
        Some(Self(escaped))
    }
}

/// One part of the package and where its copies stand.
#[derive(Debug, Clone)]
pub struct ArrangedPart {
    pub name: PartName,
    /// One transform per copy, in millimetres.
    pub copies: Vec<Affine>,
}

/// Write `parts` as one Deflate-compressed package.
///
/// `read(index)` loads the scene of one part when its turn comes and it is
/// dropped before the next is read, so memory follows the largest part rather
/// than their sum. The budget's XML ceiling bounds the whole model part.
pub fn write_arranged(
    parts: &[ArrangedPart],
    mut read: impl FnMut(usize) -> Result<(Scene, Coordinates)>,
    output: impl Write,
    budget: Budget,
    control: &Control,
) -> Result<Written> {
    control.check()?;
    for part in parts {
        for transform in &part.copies {
            validate_transform(transform)?;
        }
    }
    let mut zip = open_package(output)?;
    let mut xml = open_model(&mut zip, budget)?;
    let mut written = Written {
        objects: 0,
        items: 0,
        triangles: 0,
    };
    let mut placed = Vec::with_capacity(parts.len());
    for (index, part) in parts.iter().enumerate() {
        let (scene, coordinates) = read(index)?;
        let _held = control.charge(scene.footprint_bytes())?;
        let mut label = String::new();
        write!(label, r#" name="{}""#, part.name.0).expect("a String accepts text");
        let whole = scene.transforms() == [IDENTITY];
        let first = written.objects + 1;
        for resource in scene.resources() {
            written.objects += 1;
            let id = written.objects;
            let name = if whole { label.as_str() } else { "" };
            xml.text(format_args!(r#"<object id="{id}" type="model"{name}>"#))?;
            xml.mesh(resource, coordinates, control)?;
            xml.text(format_args!("</object>"))?;
        }
        if !whole {
            written.objects += 1;
            let id = written.objects;
            xml.text(format_args!(
                r#"<object id="{id}" type="model"{label}><components>"#
            ))?;
            let meshes = scene.instance_resources().iter().zip(scene.transforms());
            for (&resource, transform) in meshes {
                control.tick()?;
                xml.placement("component", first + resource as usize, transform)?;
            }
            xml.text(format_args!("</components></object>"))?;
        }
        written.items += part.copies.len();
        written.triangles += scene.triangle_count() * part.copies.len() as u64;
        placed.push(written.objects);
    }
    xml.text(format_args!("</resources><build>"))?;
    for (&id, part) in placed.iter().zip(parts) {
        for transform in &part.copies {
            control.tick()?;
            xml.placement("item", id, transform)?;
        }
    }
    xml.text(format_args!("</build></model>"))?;
    control.check()?;
    zip.finish()?.into_inner().flush()?;
    Ok(written)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_escaped_for_an_attribute() {
        assert_eq!(
            PartName::new(r#"Leg "A" <1> & é"#),
            Some(PartName("Leg &quot;A&quot; &lt;1&gt; &amp; é".to_owned()))
        );
    }

    #[test]
    fn a_name_that_would_not_read_back_is_refused() {
        for name in ["", "a\nb", "a\u{0}b", "a\u{FFFF}"] {
            assert_eq!(PartName::new(name), None, "{name:?}");
        }
    }
}
