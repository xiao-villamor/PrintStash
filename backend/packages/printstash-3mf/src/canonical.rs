//! Write a read [`Scene`] as a canonical 3MF package.
//!
//! The package is the smallest Core document that describes the same placed
//! geometry: one model part in millimetres, one object per unique mesh with
//! the type its source declared, and one build item per placement with its
//! composed transform. Nothing else from the source survives: no slicer
//! settings, thumbnails, materials, metadata or unreferenced parts.
//!
//! The output is deterministic. The same scene always produces the same
//! bytes: parts are written in a fixed order with fixed timestamps, and every
//! number is spelled in its shortest form that reads back to the same value.

use std::fmt::{self, Write as _};
use std::io::{self, Read, Seek, Write};

use zip::result::ZipError;
use zip::write::{SimpleFileOptions, StreamWriter};

use crate::contract::{CORE_NS, MODEL_RELATIONSHIP, RELATIONSHIPS_NS};
use crate::scene::{Affine, IDENTITY};
use crate::{Budget, Control, ReadError, Reason, Resource, Scene};

/// Why a package could not be written. The caller discards any bytes the
/// sink already received.
#[derive(Debug)]
pub enum ExportError {
    /// The STL source is not a binary or single-solid ASCII STL.
    InvalidStl,
    /// A refusal, an exhausted budget or an interruption.
    Limit(ReadError),
    /// The sink or the ZIP writer failed.
    Output(io::Error),
}

impl ExportError {
    /// A stable snake_case code for callers that cross a process boundary.
    pub fn code(&self) -> &'static str {
        match self {
            Self::InvalidStl => "invalid_stl",
            Self::Limit(error) => error.code(),
            Self::Output(_) => "output",
        }
    }
}

impl fmt::Display for ExportError {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidStl => out.write_str(self.code()),
            Self::Limit(error) => error.fmt(out),
            Self::Output(error) => error.fmt(out),
        }
    }
}

impl std::error::Error for ExportError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::InvalidStl => None,
            Self::Limit(error) => Some(error),
            Self::Output(error) => Some(error),
        }
    }
}

impl From<ReadError> for ExportError {
    fn from(error: ReadError) -> Self {
        Self::Limit(error)
    }
}

impl From<Reason> for ExportError {
    fn from(reason: Reason) -> Self {
        Self::Limit(reason.into())
    }
}

impl From<ZipError> for ExportError {
    fn from(error: ZipError) -> Self {
        match error {
            // The sink's own error, so a caller can tell what it refused.
            ZipError::Io(error) => Self::Output(error),
            other => Self::Output(io::Error::other(other)),
        }
    }
}

impl From<io::Error> for ExportError {
    fn from(error: io::Error) -> Self {
        Self::Output(error)
    }
}

pub type Result<T> = std::result::Result<T, ExportError>;

/// The precision the source stored its coordinates in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Coordinates {
    /// Binary STL: every coordinate is a float32. It is written as the
    /// shortest decimal that a float32 reader parses back to the same value.
    Float32,
    /// Text sources: coordinates are written as the shortest decimal that
    /// parses back to the same float64.
    Float64,
}

/// What a written package holds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Written {
    /// Mesh objects, one per unique placed mesh.
    pub objects: usize,
    /// Build items, one per placement.
    pub items: usize,
    /// Placed triangles once every item is expanded.
    pub triangles: u64,
}

/// Deflate level of every part. Level 6 is zlib's default: on mesh XML it
/// keeps most of level 9's saving at a fraction of its time.
pub const COMPRESSION_LEVEL: i64 = 6;

pub(crate) const MODEL_PATH: &str = "3D/3dmodel.model";
const RELATIONSHIPS: &str = crate::contract::PACKAGE_RELATIONSHIPS;
const TYPES: &str = concat!(
    r#"<?xml version="1.0" encoding="UTF-8"?>"#,
    r#"<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">"#,
    r#"<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>"#,
    r#"<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>"#,
    "</Types>",
);

/// Read a 3MF package and write its placed geometry as a canonical package.
///
/// The read applies every reader limit and refusal; see [`crate::read_scene`].
/// Units become millimetres, component assemblies become one build item per
/// placed mesh, and non-printable build items are left out, as the reader
/// leaves them out of the scene.
pub fn normalize_3mf<R: Read + Seek>(
    source: R,
    output: impl Write,
    budget: Budget,
    control: &Control,
) -> Result<Written> {
    let scene = crate::read_scene(source, budget, control)?;
    let _held = control.charge(scene.footprint_bytes())?;
    write_scene(&scene, Coordinates::Float64, output, budget, control)
}

/// Write `scene` as a canonical, Deflate-compressed 3MF package.
///
/// The model XML is bounded by the budget's XML ceiling, so the package can
/// always be read back under the budget it was written with.
pub fn write_scene(
    scene: &Scene,
    coordinates: Coordinates,
    output: impl Write,
    budget: Budget,
    control: &Control,
) -> Result<Written> {
    // A scene always places at least one mesh with at least one triangle:
    // the reader refuses empty meshes and empty builds, and an STL needs a
    // facet before it becomes a scene.
    control.check()?;

    let mut zip = open_package(output)?;
    let mut xml = open_model(&mut zip, budget)?;
    for (resource, id) in scene.resources().iter().zip(1..) {
        let kind = resource.object_type().code();
        xml.text(format_args!(r#"<object id="{id}" type="{kind}">"#))?;
        xml.mesh(resource, coordinates, control)?;
        xml.text(format_args!("</object>"))?;
    }
    xml.text(format_args!("</resources><build>"))?;
    for (&resource, transform) in scene.instance_resources().iter().zip(scene.transforms()) {
        control.tick()?;
        xml.placement("item", resource as usize + 1, transform)?;
    }
    xml.text(format_args!("</build></model>"))?;
    control.check()?;
    zip.finish()?.into_inner().flush()?;
    Ok(Written {
        objects: scene.resources().len(),
        items: scene.instance_resources().len(),
        triangles: scene.triangle_count(),
    })
}

/// Start a package: every part but the model, in their fixed order.
pub(crate) fn open_package<W: Write>(output: W) -> Result<zip::ZipWriter<StreamWriter<W>>> {
    let mut zip = zip::ZipWriter::new_stream(output);
    let options = SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated)
        .compression_level(Some(COMPRESSION_LEVEL));
    zip.start_file("[Content_Types].xml", options)?;
    zip.write_all(TYPES.as_bytes())?;
    zip.start_file(RELATIONSHIPS, options)?;
    write!(
        zip,
        r#"<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{RELATIONSHIPS_NS}"><Relationship Id="rel0" Type="{MODEL_RELATIONSHIP}" Target="/{MODEL_PATH}"/></Relationships>"#
    )?;
    zip.start_file(MODEL_PATH, options)?;
    Ok(zip)
}

/// Start the model part, up to and including `<resources>`.
pub(crate) fn open_model<W: Write + Seek>(
    zip: &mut zip::ZipWriter<W>,
    budget: Budget,
) -> Result<Xml<'_, W>> {
    let mut xml = Xml {
        sink: zip,
        written: 0,
        limit: budget.max_xml_bytes(),
        line: String::new(),
        scratch: String::new(),
    };
    xml.text(format_args!(
        r#"<?xml version="1.0" encoding="UTF-8"?><model xmlns="{CORE_NS}" unit="millimeter" xml:lang="en-US"><resources>"#
    ))?;
    Ok(xml)
}

/// The model part's writer: counts what it writes against the XML ceiling.
pub(crate) struct Xml<'a, W: Write + Seek> {
    sink: &'a mut zip::ZipWriter<W>,
    written: u64,
    limit: u64,
    line: String,
    scratch: String,
}

impl<W: Write + Seek> Xml<'_, W> {
    pub(crate) fn text(&mut self, text: fmt::Arguments<'_>) -> Result<()> {
        self.line.clear();
        self.line
            .write_fmt(text)
            .expect("a String accepts formatted text");
        self.flush_line()
    }

    fn flush_line(&mut self) -> Result<()> {
        self.written += self.line.len() as u64;
        if self.written > self.limit {
            return Err(Reason::ArchiveResourceLimit.into());
        }
        self.sink.write_all(self.line.as_bytes())?;
        Ok(())
    }

    fn vertex(&mut self, vertex: &[f64; 3], coordinates: Coordinates) -> Result<()> {
        self.line.clear();
        for (name, value) in ["<vertex x=\"", "\" y=\"", "\" z=\""]
            .into_iter()
            .zip(vertex)
        {
            self.line.push_str(name);
            number(&mut self.line, &mut self.scratch, *value, coordinates);
        }
        self.line.push_str("\"/>");
        self.flush_line()
    }

    pub(crate) fn mesh(
        &mut self,
        resource: &Resource,
        coordinates: Coordinates,
        control: &Control,
    ) -> Result<()> {
        self.text(format_args!("<mesh><vertices>"))?;
        for vertex in resource.vertices() {
            control.tick()?;
            self.vertex(vertex, coordinates)?;
        }
        self.text(format_args!("</vertices><triangles>"))?;
        for [a, b, c] in resource.triangles() {
            control.tick()?;
            self.text(format_args!(r#"<triangle v1="{a}" v2="{b}" v3="{c}"/>"#))?;
        }
        self.text(format_args!("</triangles></mesh>"))
    }

    /// An `item` or `component`: one placement of the object `id`.
    pub(crate) fn placement(&mut self, tag: &str, id: usize, transform: &Affine) -> Result<()> {
        self.line.clear();
        write!(self.line, r#"<{tag} objectid="{id}""#).expect("a String accepts text");
        if *transform != IDENTITY {
            self.line.push_str(r#" transform=""#);
            // Core spells the matrix by rows of the transposed 4x3 form:
            // m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32.
            let values = (0..4).flat_map(|column| transform.iter().map(move |row| row[column]));
            for (at, value) in values.enumerate() {
                if at > 0 {
                    self.line.push(' ');
                }
                number(
                    &mut self.line,
                    &mut self.scratch,
                    value,
                    Coordinates::Float64,
                );
            }
            self.line.push('"');
        }
        self.line.push_str("/>");
        self.flush_line()
    }
}

/// Append the shortest spelling of `value` that reads back unchanged at the
/// given precision: plain or exponent notation, whichever is shorter. Both
/// match Core's `ST_Number`. Negative zero is written as zero.
fn number(out: &mut String, scratch: &mut String, value: f64, coordinates: Coordinates) {
    let value = if value == 0.0 { 0.0 } else { value };
    scratch.clear();
    match coordinates {
        Coordinates::Float32 => {
            let single = value as f32;
            debug_assert_eq!(f64::from(single), value, "a float32 source coordinate");
            write!(scratch, "{single}").expect("a String accepts text");
            let plain = scratch.len();
            write!(scratch, "{single:e}").expect("a String accepts text");
            pick(out, scratch, plain);
        }
        Coordinates::Float64 => {
            write!(scratch, "{value}").expect("a String accepts text");
            let plain = scratch.len();
            write!(scratch, "{value:e}").expect("a String accepts text");
            pick(out, scratch, plain);
        }
    }
}

fn pick(out: &mut String, both: &str, plain: usize) {
    let (decimal, exponent) = both.split_at(plain);
    out.push_str(if exponent.len() < decimal.len() {
        exponent
    } else {
        decimal
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn spelled(value: f64, coordinates: Coordinates) -> String {
        let (mut out, mut scratch) = (String::new(), String::new());
        number(&mut out, &mut scratch, value, coordinates);
        out
    }

    #[test]
    fn numbers_take_their_shortest_exact_spelling() {
        assert_eq!(spelled(12.5, Coordinates::Float64), "12.5");
        assert_eq!(spelled(-0.0, Coordinates::Float64), "0");
        assert_eq!(spelled(1e-30, Coordinates::Float64), "1e-30");
        assert_eq!(spelled(1e21, Coordinates::Float64), "1e21");
        assert_eq!(spelled(0.1, Coordinates::Float64), "0.1");
        let single = f64::from(0.1_f32);
        assert_eq!(spelled(single, Coordinates::Float32), "0.1");
        assert_eq!(spelled(single, Coordinates::Float64), "0.10000000149011612");
    }

    #[test]
    fn spellings_read_back_to_the_same_value() {
        for value in [
            1.0 / 3.0,
            -123_456.789_012_345,
            f64::MIN_POSITIVE,
            6.02e23,
            -7.5e-12,
        ] {
            assert_eq!(
                spelled(value, Coordinates::Float64).parse::<f64>(),
                Ok(value)
            );
            let single = f64::from(value as f32);
            assert_eq!(
                spelled(single, Coordinates::Float32).parse::<f32>(),
                Ok(value as f32)
            );
        }
    }
}
