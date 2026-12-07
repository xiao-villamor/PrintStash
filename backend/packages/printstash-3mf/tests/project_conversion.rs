mod common;

use std::io::{Cursor, Read};

use common::{RELS, items, model, object, package_with, tetrahedron};
use printstash_3mf::{Control, ProjectConversion, ProjectConversionError, convert_project};
use serde_json::{Value, json};

const SETTINGS: &str = "Metadata/project_settings.config";
const MODEL_SETTINGS: &str = "Metadata/model_settings.config";

fn config() -> Value {
    json!({
        "printer_settings_id": "Bambu Lab P1P 0.4 nozzle",
        "filament_settings_id": ["Bambu PLA Basic"],
        "print_settings_id": "0.20mm Standard",
        "nozzle_diameter": ["0.4"],
        "skin_infill_line_width": "110%",
        "skeleton_infill_line_width": "100%",
        "top_color_penetration_layers": "0",
        "bottom_color_penetration_layers": "0",
        "top_shell_layers": "4",
        "bottom_shell_layers": "3",
        "unrecognized_setting": {"payload": [3, "left as saved"]},
    })
}

fn project(settings: &str, extra: &[(&str, &str)]) -> Vec<u8> {
    let model = model(&object(1, &tetrahedron()), &items([1]));
    let mut entries = vec![
        ("_rels/.rels", RELS),
        ("3D/3dmodel.model", &model),
        (SETTINGS, settings),
    ];
    entries.extend_from_slice(extra);
    package_with(&entries, zip::CompressionMethod::Deflated)
}

fn read_member(package: &[u8], name: &str) -> String {
    let mut zip = zip::ZipArchive::new(Cursor::new(package)).unwrap();
    let mut result = String::new();
    zip.by_name(name)
        .unwrap()
        .read_to_string(&mut result)
        .unwrap();
    result
}

fn convert(source: &[u8], direction: ProjectConversion) -> Result<Vec<u8>, ProjectConversionError> {
    let mut result = Vec::new();
    convert_project(source, &mut result, direction, &Control::unlimited())?;
    Ok(result)
}

#[test]
fn orca_to_bambu_preserves_effective_profile_values() {
    let source = project(&config().to_string(), &[(MODEL_SETTINGS, "<config/>")]);

    let result = convert(&source, ProjectConversion::OrcaToBambu).unwrap();

    let mut expected = config();
    expected["skin_infill_line_width"] = json!("0.44");
    expected["skeleton_infill_line_width"] = json!("0.4");
    expected["top_color_penetration_layers"] = json!("4");
    expected["bottom_color_penetration_layers"] = json!("3");
    assert_eq!(
        serde_json::from_str::<Value>(&read_member(&result, SETTINGS)).unwrap(),
        expected
    );
    assert_eq!(read_member(&result, MODEL_SETTINGS), "<config/>");
    assert_eq!(
        read_member(&result, "3D/3dmodel.model"),
        read_member(&source, "3D/3dmodel.model")
    );
}

#[test]
fn bambu_to_orca_keeps_existing_absolute_project_settings() {
    let settings = r#"{"skin_infill_line_width":"0.4","top_color_penetration_layers":"3","printer_settings_id":"Bambu Lab P1P 0.4 nozzle"}"#;
    let source = project(settings, &[]);

    let result = convert(&source, ProjectConversion::BambuToOrca).unwrap();

    assert_eq!(read_member(&result, SETTINGS), settings);
}

#[test]
fn refuses_percentages_with_mixed_nozzle_diameters() {
    let mut settings = config();
    settings["nozzle_diameter"] = json!(["0.4", "0.6"]);
    let source = project(&settings.to_string(), &[]);

    let error = convert(&source, ProjectConversion::OrcaToBambu).unwrap_err();

    assert!(matches!(
        error,
        ProjectConversionError::UnsupportedSetting("skin_infill_line_width")
    ));
}

#[test]
fn refuses_inherited_zero_paint_layers() {
    let mut settings = config();
    settings["top_shell_layers"] = json!("0");
    let source = project(&settings.to_string(), &[]);

    let error = convert(&source, ProjectConversion::OrcaToBambu).unwrap_err();

    assert!(matches!(
        error,
        ProjectConversionError::UnsupportedSetting("top_color_penetration_layers")
    ));
}

#[test]
fn refuses_a_project_with_sliced_gcode() {
    let source = project(
        &config().to_string(),
        &[("Metadata/plate_1.gcode", "; gcode")],
    );

    let error = convert(&source, ProjectConversion::OrcaToBambu).unwrap_err();

    assert!(matches!(error, ProjectConversionError::SlicedProject));
}

#[test]
fn refuses_conflicting_object_overrides() {
    let source = project(
        &config().to_string(),
        &[(
            MODEL_SETTINGS,
            r#"<config><object id="1"><metadata key="top_shell_layers" value="8"/></object></config>"#,
        )],
    );

    let error = convert(&source, ProjectConversion::OrcaToBambu).unwrap_err();

    assert!(matches!(
        error,
        ProjectConversionError::UnsupportedSetting("top_color_penetration_layers")
    ));
}

#[test]
fn refuses_a_duplicate_project_setting() {
    let source = project(r#"{"wall_loops":"1","wall_loops":"3"}"#, &[]);

    let error = convert(&source, ProjectConversion::OrcaToBambu).unwrap_err();

    assert!(matches!(error, ProjectConversionError::InvalidProfile));
}

#[test]
fn refuses_a_signed_project() {
    let source = project(
        &config().to_string(),
        &[("_xmlsignatures/sig1.xml", "<Signature/>")],
    );

    let error = convert(&source, ProjectConversion::OrcaToBambu).unwrap_err();

    assert!(matches!(error, ProjectConversionError::SignedProject));
}

#[test]
fn refuses_project_without_settings() {
    let source = common::opc(&model(&object(1, &tetrahedron()), &items([1])));

    let error = convert(&source, ProjectConversion::BambuToOrca).unwrap_err();

    assert!(matches!(error, ProjectConversionError::InvalidProfile));
}

#[test]
fn project_cli_applies_the_target_settings() {
    let path =
        std::env::temp_dir().join(format!("printstash-3mf-project-{}.3mf", std::process::id()));
    std::fs::write(&path, project(&config().to_string(), &[])).unwrap();
    let result = std::process::Command::new(env!("CARGO_BIN_EXE_printstash-3mf"))
        .arg("orca-to-bambu")
        .arg(&path)
        .output()
        .unwrap();
    std::fs::remove_file(path).unwrap();

    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let settings = read_member(&result.stdout, SETTINGS);
    assert_eq!(
        serde_json::from_str::<Value>(&settings).unwrap()["skin_infill_line_width"],
        "0.44"
    );
}

#[test]
fn refuses_a_translated_width_outside_bambu_range() {
    let mut settings = config();
    settings["skin_infill_line_width"] = json!("251%");
    let source = project(&settings.to_string(), &[]);

    let error = convert(&source, ProjectConversion::OrcaToBambu).unwrap_err();

    assert!(matches!(
        error,
        ProjectConversionError::UnsupportedSetting("skin_infill_line_width")
    ));
}

#[test]
fn translates_the_shared_enabled_vertical_shell_setting() {
    let source_key = "ensure_vertical_shell_thickness";
    for (input, direction, expected) in [
        ("enabled", ProjectConversion::BambuToOrca, "ensure_all"),
        ("ensure_all", ProjectConversion::OrcaToBambu, "enabled"),
    ] {
        let source = project(&json!({source_key: input}).to_string(), &[]);
        let result = convert(&source, direction).unwrap();
        let profile: Value = serde_json::from_str(&read_member(&result, SETTINGS)).unwrap();
        assert_eq!(profile[source_key], expected);
    }
}
