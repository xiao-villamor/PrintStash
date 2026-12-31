"""The printer a registration form describes, before anything is saved."""

from app.db.models import Printer
from app.schemas.printers import PrinterCreate


def new_printer(payload: PrinterCreate) -> Printer:
    return Printer(
        name=payload.name.strip(),
        provider=payload.provider,
        moonraker_url=(payload.moonraker_url or "").strip().rstrip("/"),
        api_key=payload.api_key or None,
        provider_variant=payload.provider_variant,
        bambu_host=payload.bambu_host,
        bambu_serial=payload.bambu_serial,
        bambu_access_code=payload.bambu_access_code,
        prusalink_url=(payload.prusalink_url or "").strip().rstrip("/") or None,
        prusalink_auth_mode=payload.prusalink_auth_mode,
        prusalink_username=payload.prusalink_username or None,
        prusalink_password=payload.prusalink_password or None,
        prusalink_api_key=payload.prusalink_api_key or None,
        elegoo_centauri_host=(payload.elegoo_centauri_host or "").strip() or None,
        elegoo_centauri_access_code=payload.elegoo_centauri_access_code or None,
        elegoo_centauri_mainboard_id=payload.elegoo_centauri_mainboard_id or None,
        octoprint_url=(payload.octoprint_url or "").strip().rstrip("/") or None,
        octoprint_api_key=payload.octoprint_api_key or None,
        creality_url=payload.creality_url,
        ultimaker_url=payload.ultimaker_url,
        raise3d_url=payload.raise3d_url,
        raise3d_password=payload.raise3d_password,
        duet_url=payload.duet_url,
        duet_password=payload.duet_password,
        flashforge_url=payload.flashforge_url,
        flashforge_serial=payload.flashforge_serial,
        flashforge_check_code=payload.flashforge_check_code,
        model_name=payload.model_name.strip() if payload.model_name else None,
        notes=payload.notes,
        group=payload.group.strip() if payload.group else None,
        provider_material_sync_enabled=payload.provider_material_sync_enabled,
        operator_release_required=payload.operator_release_required,
        cost_profile_id=payload.cost_profile_id,
    )
