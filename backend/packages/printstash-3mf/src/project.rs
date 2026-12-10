//! Translate equivalent settings between the Orca and Bambu project dialects.

use std::collections::BTreeMap;
use std::fmt;
use std::io::{self, Cursor, Read, Write};

use quick_xml::{Reader, events::Event};
use serde::de::{Error as _, MapAccess, Visitor};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::value::{RawValue, to_raw_value};
use zip::result::ZipError;
use zip::write::SimpleFileOptions;

use crate::contract::MAX_ARCHIVE_BYTES;
use crate::package::Package;
use crate::project_report::{
    ConversionReport, MAX_REPORT_BYTES, Note, REPORT_MEMBER, Scope, Status,
};
use crate::{Budget, Control, ReadError, Reason};

const PROJECT_SETTINGS: &str = "Metadata/project_settings.config";
const MODEL_SETTINGS: &str = "Metadata/model_settings.config";
const CONTENT_TYPES: &str = "[Content_Types].xml";
const MAX_SETTINGS_BYTES: u64 = 2 * 1024 * 1024;
const MAX_SETTINGS_KEYS: usize = 8192;
// Bambu Studio 02.09.02.62, PrintConfig::validate for infill line widths.
const BAMBU_MAX_LINE_WIDTH_TO_NOZZLE: f64 = 2.5;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ProjectConversion {
    OrcaToBambu,
    BambuToOrca,
}

#[derive(Debug)]
pub enum ProjectConversionError {
    Package(ReadError),
    InvalidProfile,
    UnsupportedSetting(&'static str),
    SlicedProject,
    SignedProject,
    Zip(ZipError),
}

impl fmt::Display for ProjectConversionError {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Package(error) => error.fmt(out),
            Self::InvalidProfile => out.write_str("invalid_project_profile"),
            Self::UnsupportedSetting(name) => write!(out, "unsupported_project_setting: {name}"),
            Self::SlicedProject => out.write_str("sliced_project"),
            Self::SignedProject => out.write_str("signed_project"),
            Self::Zip(error) => error.fmt(out),
        }
    }
}

impl std::error::Error for ProjectConversionError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Package(error) => Some(error),
            Self::Zip(error) => Some(error),
            _ => None,
        }
    }
}

impl From<ReadError> for ProjectConversionError {
    fn from(error: ReadError) -> Self {
        Self::Package(error)
    }
}

impl From<ZipError> for ProjectConversionError {
    fn from(error: ZipError) -> Self {
        Self::Zip(error)
    }
}

impl From<io::Error> for ProjectConversionError {
    fn from(error: io::Error) -> Self {
        Self::Zip(ZipError::Io(error))
    }
}

type Result<T> = std::result::Result<T, ProjectConversionError>;
const INVALID: ProjectConversionError = ProjectConversionError::InvalidProfile;

// Keep raw values so unknown and nested settings survive verbatim. Check
// duplicates before constructing the map rather than silently retaining one.
struct Profile(BTreeMap<String, Box<RawValue>>);

impl<'de> Deserialize<'de> for Profile {
    fn deserialize<D: Deserializer<'de>>(input: D) -> std::result::Result<Self, D::Error> {
        struct ProfileVisitor;

        impl<'de> Visitor<'de> for ProfileVisitor {
            type Value = Profile;

            fn expecting(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
                out.write_str("a nonempty project profile with unique keys")
            }

            fn visit_map<M: MapAccess<'de>>(
                self,
                mut fields: M,
            ) -> std::result::Result<Profile, M::Error> {
                let mut profile = BTreeMap::new();
                while let Some((key, value)) = fields.next_entry()? {
                    if profile.len() == MAX_SETTINGS_KEYS || profile.insert(key, value).is_some() {
                        return Err(M::Error::custom("excess or duplicate fields"));
                    }
                }
                if profile.is_empty() {
                    return Err(M::Error::custom("empty profile"));
                }
                Ok(Profile(profile))
            }
        }

        input.deserialize_map(ProfileVisitor)
    }
}

fn settings_member<R: Read + io::Seek>(
    archive: &mut zip::ZipArchive<R>,
    member: &str,
) -> Result<Option<Vec<u8>>> {
    let file = match archive.by_name(member) {
        Ok(file) => file,
        Err(ZipError::FileNotFound) => return Ok(None),
        Err(error) => return Err(error.into()),
    };
    let length = file.size();
    if length > MAX_SETTINGS_BYTES {
        return Err(ReadError::from(Reason::ArchiveResourceLimit).into());
    }
    let mut buffer = Vec::new();
    file.take(length + 1).read_to_end(&mut buffer)?;
    if buffer.len() as u64 != length {
        return Err(INVALID);
    }
    Ok(Some(buffer))
}

struct ModelSetting {
    path: String,
    key: String,
    value: Option<String>,
}

fn add_model_setting(
    settings: &mut Vec<ModelSetting>,
    path: String,
    key: String,
    value: Option<String>,
) -> Result<()> {
    if settings.len() == MAX_SETTINGS_KEYS || path.len() + key.len() > 1024 {
        return Err(ReadError::from(Reason::ArchiveResourceLimit).into());
    }
    settings.push(ModelSetting { path, key, value });
    Ok(())
}

fn model_settings(data: &[u8], control: &Control) -> Result<Vec<ModelSetting>> {
    if data.is_empty() {
        return Ok(Vec::new());
    }
    let mut xml = Reader::from_reader(data);
    let mut settings = Vec::new();
    let mut path = Vec::new();
    loop {
        control.tick()?;
        let event = xml.read_event().map_err(|_| INVALID)?;
        match event {
            Event::Start(ref node) | Event::Empty(ref node) => {
                let name = node.name().into_inner();
                if name.len() > 64 {
                    return Err(INVALID);
                }
                let object_field = name == "object"
                    || path
                        .iter()
                        .any(|entry: &String| entry.starts_with("object["));
                let mut key = None;
                let mut id = None;
                let mut value = None;
                let mut attributes = Vec::new();
                for attr in node.attributes() {
                    let attr = attr.map_err(|_| INVALID)?;
                    let normalized = attr
                        .normalized_value(quick_xml::XmlVersion::Implicit1_0)
                        .map_err(|_| INVALID)?;
                    if attr.key.as_ref() != "value"
                        && attr.key.as_ref() != "id"
                        && attr.key.as_ref().len() > 256
                    {
                        return Err(ReadError::from(Reason::ArchiveResourceLimit).into());
                    }
                    match attr.key.as_ref() {
                        "key" if normalized.len() <= 256 => key = Some(normalized.into_owned()),
                        "id" if normalized.len() <= 256 => id = Some(normalized.into_owned()),
                        "value" => value = Some(normalized.into_owned()),
                        "key" | "id" => return Err(INVALID),
                        field if object_field => {
                            attributes.push((field.to_owned(), normalized.into_owned()))
                        }
                        _ => {}
                    }
                }
                let component = id.map_or_else(|| name.to_owned(), |id| format!("{name}[{id}]"));
                if let Some(key) = key {
                    add_model_setting(&mut settings, path.join("/"), key, value)?;
                }
                if !attributes.is_empty() {
                    let location = format!("{}/{}", path.join("/"), component);
                    for (field, value) in attributes {
                        add_model_setting(
                            &mut settings,
                            location.clone(),
                            format!("@{field}"),
                            Some(value),
                        )?;
                    }
                }
                if matches!(event, Event::Start(_)) {
                    if path.len() == 16 {
                        return Err(INVALID);
                    }
                    path.push(component);
                }
            }
            Event::End(_) => {
                path.pop().ok_or(INVALID)?;
            }
            Event::DocType(_) => return Err(INVALID),
            Event::Eof if path.is_empty() => return Ok(settings),
            Event::Eof => return Err(INVALID),
            _ => {}
        }
    }
}

fn matching_override(overrides: &[ModelSetting], name: &str) -> bool {
    overrides.iter().any(|setting| setting.key == name)
}

// These fork-specific settings disappeared in target CLI re-exports of the
// checked corpus. Leave their original bytes in the file for inspection.
fn target_drops_setting(direction: ProjectConversion, key: &str) -> bool {
    match direction {
        ProjectConversion::OrcaToBambu => {
            matches!(key, "bridge_line_width" | "adaptive_pressure_advance")
        }
        ProjectConversion::BambuToOrca => key == "conformal_infill",
    }
}

fn project_text(profile: &Profile, key: &str) -> Result<Option<String>> {
    profile
        .0
        .get(key)
        .map(|raw| serde_json::from_str(raw.get()).map_err(|_| INVALID))
        .transpose()
}

fn width_replacements(
    profile: &Profile,
    overrides: &[ModelSetting],
) -> Result<Vec<(&'static str, String)>> {
    let mut replacements = Vec::new();
    for key in ["skin_infill_line_width", "skeleton_infill_line_width"] {
        let unsupported = || ProjectConversionError::UnsupportedSetting(key);
        if matching_override(overrides, key) {
            return Err(unsupported());
        }
        let Some(value) = project_text(profile, key)? else {
            continue;
        };
        let Some(percent) = value.strip_suffix('%') else {
            continue;
        };
        if matching_override(overrides, "nozzle_diameter") {
            return Err(unsupported());
        }
        let diameters: Vec<String> = serde_json::from_str(
            profile
                .0
                .get("nozzle_diameter")
                .ok_or_else(unsupported)?
                .get(),
        )
        .map_err(|_| unsupported())?;
        let [first, rest @ ..] = diameters.as_slice() else {
            return Err(unsupported());
        };
        let diameter = first.parse::<f64>().map_err(|_| unsupported())?;
        if !diameter.is_finite()
            || diameter <= 0.0
            || rest.iter().any(|d| d.parse::<f64>().ok() != Some(diameter))
        {
            return Err(unsupported());
        }
        let width = percent.parse::<f64>().map_err(|_| unsupported())? * diameter / 100.0;
        if !width.is_finite() || !(0.0..=BAMBU_MAX_LINE_WIDTH_TO_NOZZLE * diameter).contains(&width)
        {
            return Err(unsupported());
        }
        replacements.push((key, width.to_string()));
    }
    Ok(replacements)
}

const FIRST_LAYER_TRAVEL: &str = "initial_layer_travel_acceleration";
const TRAVEL_ACCELERATION: &str = "travel_acceleration";

// Orca 2.4 saves these values as scalars. Newer Orca and Bambu files
// save one value per nozzle configuration.
#[derive(Deserialize)]
#[serde(untagged)]
enum SavedAcceleration {
    Scalar(String),
    PerNozzle(Vec<String>),
}

impl SavedAcceleration {
    fn into_values(self) -> Vec<String> {
        match self {
            Self::Scalar(value) => vec![value],
            Self::PerNozzle(values) => values,
        }
    }
}

fn first_layer_travel_replacement(
    profile: &Profile,
    overrides: &[ModelSetting],
) -> Result<Option<Vec<String>>> {
    let unsupported = || ProjectConversionError::UnsupportedSetting(FIRST_LAYER_TRAVEL);
    if matching_override(overrides, FIRST_LAYER_TRAVEL) {
        return Err(unsupported());
    }
    let Some(value) = profile.0.get(FIRST_LAYER_TRAVEL) else {
        return Ok(None);
    };
    let saved: SavedAcceleration = serde_json::from_str(value.get()).map_err(|_| INVALID)?;
    let legacy_scalar = matches!(saved, SavedAcceleration::Scalar(_));
    let mut values = saved.into_values();
    if !values.iter().any(|value| value.ends_with('%')) {
        return Ok(legacy_scalar.then_some(values));
    }
    if matching_override(overrides, TRAVEL_ACCELERATION) {
        return Err(unsupported());
    }
    // Orca's first-layer travel ratio is relative to each nozzle's travel
    // acceleration. Bambu Studio expects an absolute acceleration per nozzle.
    let travel: SavedAcceleration = serde_json::from_str(
        profile
            .0
            .get(TRAVEL_ACCELERATION)
            .ok_or_else(unsupported)?
            .get(),
    )
    .map_err(|_| unsupported())?;
    let travel = travel.into_values();
    if values.len() != travel.len() {
        return Err(unsupported());
    }
    for (value, base) in values.iter_mut().zip(travel) {
        if let Some(percent) = value.strip_suffix('%') {
            let percent = percent.parse::<f64>().map_err(|_| unsupported())?;
            let base = base.parse::<f64>().map_err(|_| unsupported())?;
            let acceleration = percent * base / 100.0;
            if percent < 0.0
                || base < 0.0
                || !acceleration.is_finite()
                || acceleration > f64::from(u32::MAX)
            {
                return Err(unsupported());
            }
            *value = acceleration.to_string();
        }
    }
    Ok(Some(values))
}

fn layer_replacements(
    profile: &Profile,
    overrides: &[ModelSetting],
) -> Result<Vec<(&'static str, String)>> {
    let mut replacements = Vec::new();
    for (key, shell_key) in [
        ("top_color_penetration_layers", "top_shell_layers"),
        ("bottom_color_penetration_layers", "bottom_shell_layers"),
    ] {
        let unsupported = || ProjectConversionError::UnsupportedSetting(key);
        if matching_override(overrides, key) {
            return Err(unsupported());
        }
        let Some(value) = project_text(profile, key)? else {
            continue;
        };
        if value.parse::<u32>().map_err(|_| INVALID)? != 0 {
            continue;
        }
        if matching_override(overrides, shell_key) {
            return Err(unsupported());
        }
        let count = project_text(profile, shell_key)?.ok_or_else(unsupported)?;
        if count.parse::<u32>().map_err(|_| unsupported())? == 0 {
            return Err(unsupported());
        }
        replacements.push((key, count));
    }
    Ok(replacements)
}

const PAINT_ATTRIBUTES: [&str; 3] = ["paint_supports", "paint_seam", "paint_color"];

fn record_paint(
    archive: &mut zip::ZipArchive<Cursor<&[u8]>>,
    name: &str,
    report: &mut ConversionReport,
    remaining_scan_bytes: &mut u64,
    control: &Control,
) -> Result<()> {
    let member = archive.by_name(name)?;
    let size = member.size();
    let mut present = [false; PAINT_ATTRIBUTES.len()];
    let inspected = if size <= MAX_SETTINGS_BYTES && size <= *remaining_scan_bytes {
        *remaining_scan_bytes -= size;
        let mut bytes = Vec::new();
        member.take(size + 1).read_to_end(&mut bytes)?;
        let mut xml = Reader::from_reader(bytes.as_slice());
        'scan: loop {
            control.tick()?;
            match xml.read_event() {
                Ok(Event::Start(node) | Event::Empty(node))
                    if node.local_name().as_ref() == "triangle" =>
                {
                    for attr in node.attributes() {
                        let Ok(attr) = attr else { break 'scan false };
                        for (index, key) in PAINT_ATTRIBUTES.iter().enumerate() {
                            if attr.key.as_ref() == *key {
                                present[index] = true;
                            }
                        }
                    }
                }
                Ok(Event::Eof) => break true,
                Ok(Event::DocType(_)) | Err(_) => break false,
                _ => {}
            }
        }
    } else {
        false
    };
    for (key, present) in PAINT_ATTRIBUTES.into_iter().zip(present) {
        if present || !inspected {
            report.record(
                Scope::Painting,
                name,
                key,
                Status::Unverified,
                (None, None),
                None,
            );
        }
    }
    Ok(())
}

fn register_report_content_type(
    archive: &mut zip::ZipArchive<Cursor<&[u8]>>,
    control: &Control,
) -> Result<Option<Vec<u8>>> {
    let Some(mut data) = settings_member(archive, CONTENT_TYPES)? else {
        return Ok(None);
    };
    let mut xml = Reader::from_reader(data.as_slice());
    let mut depth = 0;
    let mut prefix = String::new();
    loop {
        control.tick()?;
        let before = usize::try_from(xml.buffer_position()).map_err(|_| INVALID)?;
        match xml.read_event().map_err(|_| INVALID)? {
            Event::Start(node) if depth == 0 => {
                if node.local_name().as_ref() != "Types" {
                    return Err(INVALID);
                }
                if let Some((name, _)) = node.name().into_inner().split_once(':') {
                    prefix = format!("{name}:");
                }
                depth += 1;
            }
            Event::Start(node) | Event::Empty(node)
                if depth == 1 && node.local_name().as_ref() == "Default" =>
            {
                let mut extension = None;
                let mut mime = None;
                for attr in node.attributes() {
                    let attr = attr.map_err(|_| INVALID)?;
                    if attr.key.as_ref() == "Extension" {
                        extension = Some(
                            attr.normalized_value(quick_xml::XmlVersion::Implicit1_0)
                                .map_err(|_| INVALID)?,
                        );
                    }
                    if attr.key.as_ref() == "ContentType" {
                        mime = Some(
                            attr.normalized_value(quick_xml::XmlVersion::Implicit1_0)
                                .map_err(|_| INVALID)?,
                        );
                    }
                }
                if extension.is_some_and(|ext| ext.eq_ignore_ascii_case("json"))
                    && mime.as_deref() == Some("application/json")
                {
                    return Ok(None);
                }
            }
            Event::Start(_) => depth += 1,
            Event::End(node) if depth == 1 && node.local_name().as_ref() == "Types" => {
                let part = format!(
                    " <{prefix}Override PartName=\"/{REPORT_MEMBER}\" ContentType=\"application/json\"/>\n"
                );
                data.splice(before..before, part.bytes());
                return Ok(Some(data));
            }
            Event::End(_) if depth > 1 => depth -= 1,
            Event::DocType(_) | Event::Eof => return Err(INVALID),
            _ => {}
        }
    }
}

/// Prepare an unsliced Orca or Bambu project for the other slicer. Rewrites
/// audited profile representations and copies all other ZIP members.
/// Unknown profile fields remain in the output, including slicer-specific
/// settings that the destination may ignore. The caller chooses the direction.
/// On error discard the output, which can contain a partial ZIP.
pub fn convert_project(
    source: &[u8],
    output: impl Write,
    direction: ProjectConversion,
    control: &Control,
) -> Result<ConversionReport> {
    control.check()?;
    if source.len() as u64 > MAX_ARCHIVE_BYTES {
        return Err(ReadError::from(Reason::ArchiveResourceLimit).into());
    }
    // Use the reader's OPC and archive admission before copying any ZIP parts.
    let package = Package::open(Cursor::new(source), Budget::default(), control)?;
    drop(package);
    let mut archive = zip::ZipArchive::new(Cursor::new(source))?;
    for name in archive.file_names() {
        let lower = name?.to_ascii_lowercase();
        if lower.ends_with(".gcode") {
            return Err(ProjectConversionError::SlicedProject);
        }
        if lower.starts_with("_xmlsignatures/") {
            return Err(ProjectConversionError::SignedProject);
        }
    }

    // Settings, report rows, temporary strings, and serialized output.
    let _settings = control.charge((MAX_SETTINGS_BYTES as usize) * 8 + MAX_SETTINGS_KEYS * 512)?;
    let content_types = register_report_content_type(&mut archive, control)?;
    let saved = settings_member(&mut archive, PROJECT_SETTINGS)?.ok_or(INVALID)?;
    let mut profile: Profile = serde_json::from_slice(&saved).map_err(|_| INVALID)?;
    const VERTICAL_SHELL: &str = "ensure_vertical_shell_thickness";
    let shell = project_text(&profile, VERTICAL_SHELL)?;
    // These are also the modes each slicer selects for the legacy value "1".
    let shell = match (direction, shell.as_deref()) {
        (ProjectConversion::BambuToOrca, Some("enabled")) => Some("ensure_all"),
        (ProjectConversion::BambuToOrca, Some("disabled")) => Some("none"),
        (ProjectConversion::OrcaToBambu, Some("ensure_all")) => Some("enabled"),
        (ProjectConversion::OrcaToBambu, Some("none")) => Some("disabled"),
        (_, Some("partial" | "ensure_moderate" | "ensure_critical_only" | "0")) => {
            return Err(ProjectConversionError::UnsupportedSetting(VERTICAL_SHELL));
        }
        _ => None,
    };
    let overrides = settings_member(&mut archive, MODEL_SETTINGS)?;
    let overrides = model_settings(overrides.as_deref().unwrap_or(b""), control)?;
    if matching_override(&overrides, VERTICAL_SHELL) {
        return Err(ProjectConversionError::UnsupportedSetting(VERTICAL_SHELL));
    }
    let mut strings = Vec::new();
    if direction == ProjectConversion::OrcaToBambu {
        strings.extend(width_replacements(&profile, &overrides)?);
        strings.extend(layer_replacements(&profile, &overrides)?);
    }
    if let Some(value) = shell {
        strings.push((VERTICAL_SHELL, value.to_owned()));
    }
    let mut replacements = BTreeMap::new();
    for (key, value) in strings {
        replacements.insert(key, to_raw_value(&value).map_err(|_| INVALID)?);
    }
    if direction == ProjectConversion::OrcaToBambu
        && let Some(value) = first_layer_travel_replacement(&profile, &overrides)?
    {
        replacements.insert(
            FIRST_LAYER_TRAVEL,
            to_raw_value(&value).map_err(|_| INVALID)?,
        );
    }
    let changed = !replacements.is_empty();
    let mut report = ConversionReport::new(direction);
    for (key, saved) in &mut profile.0 {
        control.tick()?;
        let lost = target_drops_setting(direction, key);
        let note = if lost {
            Some(Note::TargetDropsSetting)
        } else if matches!(key.as_str(), "inherits" | "inherits_group")
            || key.ends_with("_settings_id")
        {
            Some(Note::PresetResolution)
        } else if key == "different_settings_to_system" {
            Some(Note::SourceBaseline)
        } else {
            None
        };
        let (status, values) = if let Some(replacement) = replacements.get(key.as_str()) {
            let from = saved.clone();
            *saved = replacement.clone();
            (Status::Translated, (Some(from), Some(saved.clone())))
        } else {
            // Profile names may resolve to different installed presets. The
            // different_settings_to_system list describes the original fork.
            let status = if lost {
                Status::Lost
            } else {
                Status::Unverified
            };
            (status, (note.map(|_| saved.clone()), None))
        };
        report.record(
            Scope::ProjectSetting,
            PROJECT_SETTINGS,
            key,
            status,
            values,
            note,
        );
    }
    for ModelSetting { path, key, value } in overrides {
        control.tick()?;
        report.record(
            Scope::ModelSetting,
            MODEL_SETTINGS,
            &format!("{path}/{key}"),
            Status::Unverified,
            (
                value
                    .as_ref()
                    .map(to_raw_value)
                    .transpose()
                    .map_err(|_| INVALID)?,
                None,
            ),
            None,
        );
    }
    let converted = if changed {
        let bytes = serde_json::to_vec(&profile.0).map_err(|_| INVALID)?;
        if bytes.len() as u64 > MAX_SETTINGS_BYTES {
            return Err(ReadError::from(Reason::ArchiveResourceLimit).into());
        }
        Some(bytes)
    } else {
        None
    };
    control.check()?;

    let mut output = zip::ZipWriter::new_stream(output);
    let mut remaining_scan_bytes = 16 * 1024 * 1024;
    for at in 0..archive.len() {
        control.check()?;
        let name = archive.by_index_raw(at)?.name()?.into_owned();
        let lower_name = name.to_ascii_lowercase();
        let is_profile = name == PROJECT_SETTINGS;
        if name.eq_ignore_ascii_case(REPORT_MEMBER) {
            return Err(ProjectConversionError::UnsupportedSetting(
                "existing_conversion_report",
            ));
        }
        let rewritten = match name.as_str() {
            PROJECT_SETTINGS => converted.as_deref(),
            CONTENT_TYPES => content_types.as_deref(),
            _ => None,
        };
        let status = if rewritten.is_some() {
            Status::Translated
        } else if lower_name.ends_with(".model")
            || lower_name.ends_with(".rels")
            || lower_name.ends_with(".png")
            || name == "[Content_Types].xml"
            || name == MODEL_SETTINGS
            || is_profile
        {
            Status::Preserved
        } else {
            Status::Unverified
        };
        let note = lower_name
            .starts_with("metadata/orca_")
            .then_some(Note::ForkSpecific);
        report.record(Scope::Member, &name, &name, status, (None, None), note);
        if lower_name.ends_with(".model") {
            record_paint(
                &mut archive,
                &name,
                &mut report,
                &mut remaining_scan_bytes,
                control,
            )?;
        }
        match rewritten {
            Some(data) => {
                output.start_file(
                    name,
                    SimpleFileOptions::default()
                        .compression_method(zip::CompressionMethod::Deflated)
                        .compression_level(Some(1)),
                )?;
                output.write_all(data)?;
            }
            None => output.raw_copy_file(archive.by_index_raw(at)?)?,
        }
    }
    let report_bytes = serde_json::to_vec(&report).map_err(|_| INVALID)?;
    if report_bytes.len() > MAX_REPORT_BYTES {
        return Err(ReadError::from(Reason::ArchiveResourceLimit).into());
    }
    output.start_file(
        REPORT_MEMBER,
        SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated),
    )?;
    output.write_all(&report_bytes)?;
    output.finish()?.into_inner().flush()?;
    Ok(report)
}
