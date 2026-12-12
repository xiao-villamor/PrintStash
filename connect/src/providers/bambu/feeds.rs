use super::super::Feed;
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};

fn index(value: &Value) -> Option<u64> {
    value.as_u64().or_else(|| value.as_str()?.parse().ok())
}

fn hex(value: &Value) -> Option<u64> {
    value
        .as_u64()
        .or_else(|| u64::from_str_radix(value.as_str()?, 16).ok())
}

fn slot(tray: &Value, key: String, label: String, present: Option<bool>) -> Value {
    let material = tray["tray_type"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty() && s.len() <= 128);
    let color = tray["tray_color"]
        .as_str()
        .and_then(|s| s.get(..6))
        .filter(|s| s.bytes().all(|c| c.is_ascii_hexdigit()))
        .map(|s| format!("#{}", s.to_ascii_uppercase()));
    let empty = present == Some(false)
        || index(&tray["state"]) == Some(8)
        || (present.is_none()
            && tray["tray_type"] == ""
            && !matches!(index(&tray["state"]), Some(9..=11)));
    let state = if empty {
        "empty"
    } else if material.is_some() {
        "loaded"
    } else {
        "unknown"
    };
    let mut slot = json!({"slot_key":key,"label":label,"tool_key":"tool0","state":state,
        "material_type":material.filter(|_|!empty),"color_hex":color.filter(|_|!empty)});
    if let Some(uuid) = tray["tray_uuid"]
        .as_str()
        .filter(|id| !empty && id.len() <= 128 && !id.trim_matches(['-', '0']).is_empty())
    {
        slot["tray_uuid"] = json!(uuid);
    }
    slot
}

pub(super) fn slots(report: &Value) -> Vec<Value> {
    let mut values = Vec::new();
    let bits = hex(&report["ams"]["tray_exist_bits"]);
    if let Some(units) = report["ams"]["ams"].as_array() {
        for unit in units.iter().take(4) {
            let Some(u) = index(&unit["id"]).filter(|n| *n < 4) else {
                continue;
            };
            let Some(trays) = unit["tray"].as_array() else {
                continue;
            };
            for tray in trays.iter().take(4) {
                let Some(t) = index(&tray["id"]).filter(|n| *n < 4) else {
                    continue;
                };
                let present = bits.map(|b| b & (1 << (4 * u + t)) != 0);
                values.push(slot(
                    tray,
                    format!("ams:{u}:{t}"),
                    format!("AMS {u} tray {t}"),
                    present,
                ));
            }
        }
    }
    if report["vt_tray"].is_object() {
        values.push(slot(
            &report["vt_tray"],
            "external".into(),
            "External spool".into(),
            None,
        ));
    }
    values
}

pub(super) fn apply(
    serial: &str,
    report: &Value,
    feeds: &[Feed],
    command: &mut Value,
) -> Result<()> {
    ensure!(
        matches!(
            serial.get(..3),
            Some("00M" | "31B" | "03W" | "01P" | "01S" | "030" | "039")
        ) && !report["vir_slot"]
            .as_array()
            .is_some_and(|feeds| feeds.iter().any(|f| index(&f["id"]) == Some(254))),
        "unsupported feed mapping"
    );
    ensure!(
        (1..=256).contains(&feeds.len()) && feeds.iter().any(|f| f.slot != -1),
        "missing mapping"
    );
    let units = report["ams"]["ams"].as_array().context("missing AMS")?;
    let mut known = std::collections::HashSet::new();
    for unit in units {
        let id = index(&unit["id"]).context("unknown feed")?;
        ensure!(
            id < 4 && known.insert(id) && hex(&unit["info"]).is_none_or(|n| n & 15 <= 2),
            "unsupported AMS"
        );
    }
    let slots = slots(report);
    let mut flat = Vec::new();
    let mut structured = Vec::new();
    for feed in feeds {
        let (unit, tray, key) = match feed.slot {
            -1 => (255, 255, None),
            255 => (255, 0, Some("external".to_owned())),
            n @ 0..=15 => (n / 4, n % 4, Some(format!("ams:{}:{}", n / 4, n % 4))),
            _ => bail!("invalid feed"),
        };
        if let Some(key) = key {
            let mut matching = slots.iter().filter(|s| s["slot_key"] == key);
            let tray = matching.next().context("missing tray")?;
            ensure!(
                matching.next().is_none()
                    && tray["state"] == "loaded"
                    && tray["material_type"]
                        .as_str()
                        .is_some_and(|m| m.eq_ignore_ascii_case(&feed.material))
                    && tray["color_hex"] == feed.color,
                "changed filament"
            );
        }
        flat.push(if unit == 255 { -1 } else { feed.slot });
        structured.push(json!({"ams_id":unit,"slot_id":tray}));
    }
    if units.len() == 2 && flat.len() < 8 {
        flat.resize(8, -1);
    }
    command["use_ams"] = json!(flat.iter().any(|n| *n >= 0));
    command["ams_mapping"] = json!(flat);
    command["ams_mapping2"] = json!(structured);
    Ok(())
}
