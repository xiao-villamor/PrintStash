//! Refusals keep the reference's three distinct classes and its reason codes;
//! an interruption by the caller's own limits is a fourth, separate outcome.

use std::fmt;

use crate::control::Interruption;

/// Why a read stopped, as the reference application distinguishes it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ErrorClass {
    /// The source is malformed or violates the 3MF Core contract.
    Invalid,
    /// A reached model requires semantics this reader does not implement.
    UnsupportedCapability,
    /// The source is valid as far as read, but exceeds the work budget, the
    /// memory ceiling or the deadline.
    Budget,
    /// The caller cancelled the operation; nothing is known about the source.
    Cancelled,
}

impl ErrorClass {
    pub fn code(self) -> &'static str {
        match self {
            Self::Invalid => "invalid",
            Self::UnsupportedCapability => "unsupported_capability",
            Self::Budget => "budget",
            Self::Cancelled => "cancelled",
        }
    }
}

macro_rules! reasons {
    ($($variant:ident => ($code:literal, $class:ident)),+ $(,)?) => {
        /// Reason codes, spelled exactly as the reference's `GeometryError`.
        #[derive(Debug, Clone, Copy, PartialEq, Eq)]
        pub enum Reason { $($variant),+ }

        impl Reason {
            pub const ALL: &[Reason] = &[$(Reason::$variant),+];

            pub fn code(self) -> &'static str {
                match self { $(Reason::$variant => $code),+ }
            }

            pub fn class(self) -> ErrorClass {
                match self { $(Reason::$variant => ErrorClass::$class),+ }
            }
        }
    };
}

reasons! {
    InvalidSceneBudget => ("invalid_scene_budget", Invalid),
    Invalid3mf => ("invalid_3mf", Invalid),
    InvalidArchive => ("invalid_archive", Invalid),
    DuplicateArchiveEntry => ("duplicate_archive_entry", Invalid),
    EmptyScene => ("empty_scene", Invalid),
    XmlDoctypeForbidden => ("xml_doctype_forbidden", Invalid),
    Invalid3mfRelationship => ("invalid_3mf_relationship", Invalid),
    UnsafeResourcePath => ("unsafe_resource_path", Invalid),
    Invalid3mfModel => ("invalid_3mf_model", Invalid),
    InvalidRequiredExtension => ("invalid_required_extension", Invalid),
    UnsupportedUnit => ("unsupported_unit", Invalid),
    DuplicateResource => ("duplicate_resource", Invalid),
    MissingResource => ("missing_resource", Invalid),
    InvalidResourceId => ("invalid_resource_id", Invalid),
    InvalidResourcePath => ("invalid_resource_path", Invalid),
    InvalidTransform => ("invalid_transform", Invalid),
    DegenerateTransform => ("degenerate_transform", Invalid),
    CyclicResource => ("cyclic_resource", Invalid),
    NonfiniteGeometry => ("nonfinite_geometry", Invalid),
    InvalidFaces => ("invalid_faces", Invalid),
    DegenerateSurface => ("degenerate_surface", Invalid),
    NumericRange => ("numeric_range", Invalid),
    ArchiveResourceLimit => ("archive_resource_limit", Budget),
    ResourceLimit => ("resource_limit", Budget),
    SceneResourceLimit => ("scene_resource_limit", Budget),
    SceneDepthLimit => ("scene_depth_limit", Budget),
}

/// Why an operation produced no result. A refusal is terminal for the source;
/// an unsupported capability carries the resolved namespace URI, never the
/// document-local prefix; an interruption says nothing about the source.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReadError {
    Rejected(Reason),
    UnsupportedCapability(String),
    Interrupted(Interruption),
}

impl ReadError {
    pub const UNSUPPORTED_CAPABILITY: &'static str = "unsupported_3mf_capability";

    pub fn class(&self) -> ErrorClass {
        match self {
            Self::Rejected(reason) => reason.class(),
            Self::UnsupportedCapability(_) => ErrorClass::UnsupportedCapability,
            Self::Interrupted(Interruption::Cancelled) => ErrorClass::Cancelled,
            Self::Interrupted(_) => ErrorClass::Budget,
        }
    }

    pub fn code(&self) -> &'static str {
        match self {
            Self::Rejected(reason) => reason.code(),
            Self::UnsupportedCapability(_) => Self::UNSUPPORTED_CAPABILITY,
            Self::Interrupted(interruption) => interruption.code(),
        }
    }
}

impl From<Reason> for ReadError {
    fn from(reason: Reason) -> Self {
        Self::Rejected(reason)
    }
}

impl From<Interruption> for ReadError {
    fn from(interruption: Interruption) -> Self {
        Self::Interrupted(interruption)
    }
}

impl fmt::Display for ReadError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Rejected(_) | Self::Interrupted(_) => f.write_str(self.code()),
            Self::UnsupportedCapability(namespace) => {
                write!(f, "{}: {namespace}", Self::UNSUPPORTED_CAPABILITY)
            }
        }
    }
}

impl std::error::Error for ReadError {}

pub type Result<T> = std::result::Result<T, ReadError>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reason_codes_are_unique() {
        let mut codes: Vec<_> = Reason::ALL.iter().map(|reason| reason.code()).collect();
        codes.sort_unstable();
        codes.dedup();
        assert_eq!(codes.len(), Reason::ALL.len());
    }

    #[test]
    fn unsupported_capability_is_its_own_class() {
        let error = ReadError::UnsupportedCapability("urn:x".into());
        assert_eq!(error.class(), ErrorClass::UnsupportedCapability);
        assert_eq!(error.code(), "unsupported_3mf_capability");
    }

    #[test]
    fn interruptions_never_reuse_a_refusal_code() {
        for interruption in Interruption::ALL {
            let error = ReadError::from(*interruption);
            assert!(
                Reason::ALL
                    .iter()
                    .all(|reason| reason.code() != error.code())
            );
        }
        assert_eq!(
            ReadError::from(Interruption::Cancelled).class(),
            ErrorClass::Cancelled
        );
        assert_eq!(
            ReadError::from(Interruption::MemoryLimit).class(),
            ErrorClass::Budget
        );
    }
}
