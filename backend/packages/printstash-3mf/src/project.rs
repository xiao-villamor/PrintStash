//! Translate equivalent settings between the Orca and Bambu project dialects.

use std::collections::BTreeMap;
use std::fmt;
use std::io::{self, Cursor, Read, Write};

use quick_xml::{Reader, events::Event};
use serde::de::{Error as _, MapAccess, Visitor};
use serde::{Deserialize, Deserializer};
use serde_json::value::{RawValue, to_raw_value};
use zip::result::ZipError;
use zip::write::SimpleFileOptions;

use crate::contract::MAX_ARCHIVE_BYTES;
use crate::package::Package;
use crate::{Budget, Control, ReadError, Reason};

const PROJECT_SETTINGS: &str = "Metadata/project_settings.config";
const MODEL_SETTINGS: &str = "Metadata/model_settings.config";
const MAX_SETTINGS_BYTES: u64 = 2 * 1024 * 1024;
const MAX_SETTINGS_KEYS: usize = 8192;
// Bambu Studio 02.09.02.62, PrintConfig::validate for infill line widths.
const BAMBU_MAX_LINE_WIDTH_TO_NOZZLE: f64 = 2.5;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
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

fn matching_override(data: &[u8], names: &[&str], control: &Control) -> Result<bool> {
    let mut xml = Reader::from_reader(data);
    loop {
        control.tick()?;
        match xml.read_event().map_err(|_| INVALID)? {
            Event::Start(node) | Event::Empty(node) => {
                for attr in node.attributes() {
                    let attr = attr.map_err(|_| INVALID)?;
                    if attr.key.as_ref() == "key"
                        && names.contains(
                            &attr
                                .normalized_value(quick_xml::XmlVersion::Implicit1_0)
                                .map_err(|_| INVALID)?
                                .as_ref(),
                        )
                    {
                        return Ok(true);
                    }
                }
            }
            Event::DocType(_) => return Err(INVALID),
            Event::Eof => return Ok(false),
            _ => {}
        }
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
    overrides: &[u8],
    control: &Control,
) -> Result<Vec<(&'static str, String)>> {
    let mut replacements = Vec::new();
    for key in ["skin_infill_line_width", "skeleton_infill_line_width"] {
        let unsupported = || ProjectConversionError::UnsupportedSetting(key);
        if matching_override(overrides, &[key], control)? {
            return Err(unsupported());
        }
        let Some(value) = project_text(profile, key)? else {
            continue;
        };
        let Some(percent) = value.strip_suffix('%') else {
            continue;
        };
        if matching_override(overrides, &["nozzle_diameter"], control)? {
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

fn layer_replacements(
    profile: &Profile,
    overrides: &[u8],
    control: &Control,
) -> Result<Vec<(&'static str, String)>> {
    let mut replacements = Vec::new();
    for (key, shell_key) in [
        ("top_color_penetration_layers", "top_shell_layers"),
        ("bottom_color_penetration_layers", "bottom_shell_layers"),
    ] {
        let unsupported = || ProjectConversionError::UnsupportedSetting(key);
        if matching_override(overrides, &[key], control)? {
            return Err(unsupported());
        }
        let Some(value) = project_text(profile, key)? else {
            continue;
        };
        if value.parse::<u32>().map_err(|_| INVALID)? != 0 {
            continue;
        }
        if matching_override(overrides, &[shell_key], control)? {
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
) -> Result<()> {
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

    // Settings, temporary strings, JSON map storage and reserialization.
    let _settings = control.charge((MAX_SETTINGS_BYTES as usize) * 5 + MAX_SETTINGS_KEYS * 256)?;
    let saved = settings_member(&mut archive, PROJECT_SETTINGS)?.ok_or(INVALID)?;
    let mut profile: Profile = serde_json::from_slice(&saved).map_err(|_| INVALID)?;
    const VERTICAL_SHELL: &str = "ensure_vertical_shell_thickness";
    let shell = project_text(&profile, VERTICAL_SHELL)?;
    // These are also the modes each slicer selects for the legacy value "1".
    let shell = match (direction, shell.as_deref()) {
        (ProjectConversion::BambuToOrca, Some("enabled")) => Some("ensure_all"),
        (ProjectConversion::OrcaToBambu, Some("ensure_all")) => Some("enabled"),
        _ => None,
    };
    let mut replacements = Vec::new();
    if direction == ProjectConversion::OrcaToBambu || shell.is_some() {
        let overrides = settings_member(&mut archive, MODEL_SETTINGS)?;
        let overrides = overrides.as_deref().unwrap_or(b"");
        if direction == ProjectConversion::OrcaToBambu {
            replacements.extend(width_replacements(&profile, overrides, control)?);
            replacements.extend(layer_replacements(&profile, overrides, control)?);
        }
        if let Some(value) = shell {
            if matching_override(overrides, &[VERTICAL_SHELL], control)? {
                return Err(ProjectConversionError::UnsupportedSetting(VERTICAL_SHELL));
            }
            replacements.push((VERTICAL_SHELL, value.to_owned()));
        }
    }
    let converted = if replacements.is_empty() {
        None
    } else {
        for (key, value) in replacements {
            profile
                .0
                .insert(key.to_owned(), to_raw_value(&value).map_err(|_| INVALID)?);
        }
        let bytes = serde_json::to_vec(&profile.0).map_err(|_| INVALID)?;
        if bytes.len() as u64 > MAX_SETTINGS_BYTES {
            return Err(ReadError::from(Reason::ArchiveResourceLimit).into());
        }
        Some(bytes)
    };
    control.check()?;

    let mut output = zip::ZipWriter::new_stream(output);
    for at in 0..archive.len() {
        control.check()?;
        let entry = archive.by_index_raw(at)?;
        let is_profile = entry.name()?.as_ref() == PROJECT_SETTINGS;
        match converted.as_ref().filter(|_| is_profile) {
            Some(data) => {
                output.start_file(
                    PROJECT_SETTINGS,
                    SimpleFileOptions::default()
                        .compression_method(zip::CompressionMethod::Deflated)
                        .compression_level(Some(1)),
                )?;
                output.write_all(data)?;
            }
            None => output.raw_copy_file(entry)?,
        }
    }
    output.finish()?.into_inner().flush()?;
    Ok(())
}
