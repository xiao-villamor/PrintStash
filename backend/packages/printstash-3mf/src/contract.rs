//! The frozen reference contract this reader reproduces.
//!
//! Every value mirrors the Python XML reader and scene measurer it is compared
//! against. `backend/benchmarks/mesh/rust-3mf-contract.json` is the shared
//! record: a Rust test pins these constants to it and a Python test pins the
//! Python reference to the same file, so neither side can drift silently.

use crate::error::{ReadError, Reason};

pub const CONTRACT: &str = "printstash-3mf/measure@1";

pub const CORE_NS: &str = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02";
pub const PRODUCTION_NS: &str = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06";
pub const RELATIONSHIPS_NS: &str = "http://schemas.openxmlformats.org/package/2006/relationships";
pub const MODEL_RELATIONSHIP: &str = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel";
pub const PACKAGE_RELATIONSHIPS: &str = "_rels/.rels";
pub const CONVENTIONAL_ROOT: &str = "3d/3dmodel.model";

/// Millimetres per model unit, in the reference's declaration order.
pub const UNITS: [(&str, f64); 6] = [
    ("micron", 0.001),
    ("millimeter", 1.0),
    ("centimeter", 10.0),
    ("inch", 25.4),
    ("foot", 304.8),
    ("meter", 1000.0),
];
pub const DEFAULT_UNIT: &str = "millimeter";

pub const MAX_ARCHIVE_ENTRIES: usize = 4096;
pub const MAX_ARCHIVE_BYTES: u64 = 512 * 1024 * 1024;
pub const MAX_COMPRESSION_RATIO: u64 = 200;
pub const MAX_RELATIONSHIP_BYTES: u64 = 1024 * 1024;
/// `mesh_3mf_max_xml_mb` default and its settings ceiling, in bytes.
pub const DEFAULT_MAX_XML_BYTES: u64 = 256 * 1024 * 1024;
pub const MAX_XML_BYTES_CEILING: u64 = 512 * 1024 * 1024;
pub const MAX_INDEXED_OBJECTS: usize = 4096;
pub const MAX_BUILD_ITEMS: usize = 2048;
pub const MAX_PENDING_REFERENCES: usize = 4096;
pub const MAX_SCENE_RESOURCES: usize = 4096;
pub const MAX_SCENE_INSTANCES: usize = 2048;
pub const MAX_SCENE_DEPTH: usize = 64;
pub const MAX_ANALYSIS_FACES: usize = 2_000_000;
pub const MAX_ANALYSIS_VERTICES: usize = 3 * MAX_ANALYSIS_FACES;
/// libxml2's limits without `huge_tree`, which the reference parser keeps.
pub const MAX_XML_DEPTH: usize = 256;
pub const MAX_XML_TOKEN_BYTES: usize = 10_000_000;
/// `validate_transform`: smallest singular value relative to the largest.
pub const SINGULAR_RATIO: f64 = 1e-12;
/// Every part is inflated at most twice: one index pass, one geometry pass.
pub const MAX_PASSES_PER_PART: u64 = 2;

pub fn unit_scale(name: &str) -> Option<f64> {
    UNITS
        .iter()
        .find(|(unit, _)| *unit == name)
        .map(|(_, scale)| *scale)
}

/// The caller's explicit work budget, validated before any read.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Budget {
    max_faces: usize,
    max_xml_bytes: u64,
}

impl Budget {
    pub fn new(max_faces: usize, max_xml_bytes: u64) -> Result<Self, ReadError> {
        if !(1..=MAX_ANALYSIS_FACES).contains(&max_faces)
            || !(1..=MAX_XML_BYTES_CEILING).contains(&max_xml_bytes)
        {
            return Err(ReadError::Rejected(Reason::InvalidSceneBudget));
        }
        Ok(Self {
            max_faces,
            max_xml_bytes,
        })
    }

    pub fn max_faces(self) -> usize {
        self.max_faces
    }

    pub fn max_xml_bytes(self) -> u64 {
        self.max_xml_bytes
    }
}

impl Default for Budget {
    fn default() -> Self {
        Self {
            max_faces: MAX_ANALYSIS_FACES,
            max_xml_bytes: DEFAULT_MAX_XML_BYTES,
        }
    }
}

/// The contract as data, for the CLI and the pinning test.
pub fn describe() -> serde_json::Value {
    let reasons: serde_json::Map<String, serde_json::Value> = Reason::ALL
        .iter()
        .map(|reason| (reason.code().to_owned(), reason.class().code().into()))
        .chain(std::iter::once((
            ReadError::UNSUPPORTED_CAPABILITY.to_owned(),
            crate::error::ErrorClass::UnsupportedCapability
                .code()
                .into(),
        )))
        .collect();
    serde_json::json!({
        "contract": CONTRACT,
        "namespaces": {
            "core": CORE_NS,
            "production": PRODUCTION_NS,
            "relationships": RELATIONSHIPS_NS,
            "model_relationship": MODEL_RELATIONSHIP,
        },
        "units": UNITS.iter().map(|(name, scale)| ((*name).to_owned(), serde_json::json!(scale))).collect::<serde_json::Map<_, _>>(),
        "limits": {
            "max_archive_entries": MAX_ARCHIVE_ENTRIES,
            "max_archive_bytes": MAX_ARCHIVE_BYTES,
            "max_compression_ratio": MAX_COMPRESSION_RATIO,
            "max_relationship_bytes": MAX_RELATIONSHIP_BYTES,
            "default_max_xml_bytes": DEFAULT_MAX_XML_BYTES,
            "max_xml_bytes_ceiling": MAX_XML_BYTES_CEILING,
            "max_indexed_objects": MAX_INDEXED_OBJECTS,
            "max_build_items": MAX_BUILD_ITEMS,
            "max_pending_references": MAX_PENDING_REFERENCES,
            "max_scene_resources": MAX_SCENE_RESOURCES,
            "max_scene_instances": MAX_SCENE_INSTANCES,
            "max_scene_depth": MAX_SCENE_DEPTH,
            "max_analysis_faces": MAX_ANALYSIS_FACES,
            "max_analysis_vertices": MAX_ANALYSIS_VERTICES,
            "singular_ratio": SINGULAR_RATIO,
        },
        "reasons": reasons,
        "interruptions": crate::control::Interruption::ALL
            .iter()
            .map(|interruption| {
                let class = ReadError::Interrupted(*interruption).class();
                (interruption.code().to_owned(), serde_json::json!(class.code()))
            })
            .collect::<serde_json::Map<_, _>>(),
    })
}
