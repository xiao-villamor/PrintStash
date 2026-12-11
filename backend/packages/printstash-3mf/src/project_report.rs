//! Evidence attached to a converted project before it leaves PrintStash.

use serde::Serialize;
use serde_json::value::RawValue;

pub const REPORT_MEMBER: &str = "Metadata/printstash_conversion.json";
pub const MAX_REPORT_BYTES: usize = 2 * 1024 * 1024;

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Status {
    Preserved,
    Translated,
    Lost,
    Unverified,
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Scope {
    Member,
    ProjectSetting,
    ModelSetting,
    Painting,
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Note {
    PresetResolution,
    SourceBaseline,
    ForkSpecific,
    TargetDropsSetting,
}

#[derive(Serialize)]
struct Property {
    scope: Scope,
    member: String,
    key: String,
    status: Status,
    #[serde(skip_serializing_if = "Option::is_none")]
    note: Option<Note>,
    #[serde(skip_serializing_if = "Option::is_none")]
    source_value: Option<Box<RawValue>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    target_value: Option<Box<RawValue>>,
}

/// The ZIP's report records byte preservation separately from target behavior.
#[derive(Serialize)]
pub struct ConversionReport {
    pub(crate) direction: crate::ProjectConversion,
    properties: Vec<Property>,
}

impl ConversionReport {
    /// Serialize the same report that appears in the converted ZIP.
    pub fn to_json(&self) -> serde_json::Result<String> {
        serde_json::to_string(self)
    }

    pub(crate) fn new(direction: crate::ProjectConversion) -> Self {
        Self {
            direction,
            properties: Vec::new(),
        }
    }

    pub(crate) fn record(
        &mut self,
        scope: Scope,
        member: &str,
        key: &str,
        status: Status,
        values: (Option<Box<RawValue>>, Option<Box<RawValue>>),
        note: Option<Note>,
    ) {
        let (from, to) = values;
        self.properties.push(Property {
            scope,
            member: member.to_owned(),
            key: key.to_owned(),
            status,
            note,
            source_value: from,
            target_value: to,
        });
    }
}
