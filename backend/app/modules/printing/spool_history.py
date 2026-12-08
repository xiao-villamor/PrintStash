"""Store spool evidence attributed to a print attempt by its printer."""

import asyncio
from collections.abc import Sequence
from typing import Any, Literal, cast

from app.db.models import PrintJob
from app.db.session import get_session_factory
from app.modules.administration import runtime_config
from app.modules.printing.moonraker import MoonrakerClient, MoonrakerError
from app.modules.printing.print_spools import spool_catalog_key
from app.modules.printing.spoolman import SpoolmanClient, SpoolmanError
from app.schemas.print_spools import ReportedPrintSpool

SpoolProvider = Literal["spoolman", "filaman"]
SpoolIdentity = tuple[SpoolProvider, int]


def reported_spools_from_history(auxiliary_data: object) -> list[ReportedPrintSpool]:
    if not isinstance(auxiliary_data, list):
        return []
    result: dict[SpoolIdentity, ReportedPrintSpool] = {}
    for item in auxiliary_data:
        if not isinstance(item, dict) or item.get("name") != "spool_ids":
            continue
        provider, values = item.get("provider"), item.get("value")
        if provider not in ("spoolman", "filaman") or not isinstance(values, list):
            continue
        source = cast(SpoolProvider, provider)
        for value in values:
            if type(value) is int and value > 0 and (source, value) not in result:
                result[source, value] = ReportedPrintSpool(
                    provider=source, spool_id=value
                )
    return list(result.values())


def apply_reported_spools(job: PrintJob, spools: Sequence[ReportedPrintSpool]) -> bool:
    previous = job.reported_spools or []
    snapshots = {(row["provider"], row["spool_id"]): row for row in previous}
    for spool in spools:
        key = (spool.provider, spool.spool_id)
        saved = snapshots.get(key)
        if saved is not None and saved.get("catalog_key") not in (None, spool.catalog_key):
            continue
        values = spool.model_dump()
        snapshots[key] = (
            values
            if saved is None
            else {
                k: saved.get(k) if saved.get(k) is not None else v
                for k, v in values.items()
            }
        )
    updated = list(snapshots.values())
    if updated == previous:
        return False
    job.reported_spools = updated
    return True


def _catalog_config() -> tuple[str, str | None] | None:
    with get_session_factory().scoped_session() as session:
        if not runtime_config.spoolman_enabled(session):
            return None
        config = runtime_config.spoolman_config(session)
        base_url = config.get("base_url")
        return (base_url, config.get("api_key")) if base_url else None


def _matches_catalog(entry: object, provider: SpoolProvider, base_url: str) -> bool:
    if not isinstance(entry, dict):
        return False
    value = entry.get("server")
    if not isinstance(value, str):
        return False
    url = value.rstrip("/")
    if provider == "filaman":
        # FilaMan's native component and Spoolman compatibility API share a
        # server. Match only the documented root and compatibility path.
        url = url.removesuffix("/api/v1").removesuffix("/api") + "/spoolman"
    return spool_catalog_key(url) == spool_catalog_key(base_url)


async def catalog_spools_for_history(
    printer: MoonrakerClient, history: Sequence[dict[str, Any]]
) -> dict[SpoolIdentity, ReportedPrintSpool]:
    identities = {
        (spool.provider, spool.spool_id)
        for entry in history
        for spool in reported_spools_from_history(entry.get("auxiliary_data"))
    }
    if not identities:
        return {}
    catalog = await asyncio.to_thread(_catalog_config)
    if catalog is None:
        return {}
    base_url, api_key = catalog
    try:
        response = await printer.server_config()
    except MoonrakerError:
        return {}
    result = response.get("result")
    sections = result.get("config") if isinstance(result, dict) else None
    if not isinstance(sections, dict):
        return {}
    proven = [
        (provider, spool_id)
        for provider, spool_id in sorted(identities)
        if _matches_catalog(sections.get(provider), provider, base_url)
    ][:64]
    client = SpoolmanClient(base_url, api_key)
    catalog_key = spool_catalog_key(base_url)

    async def resolve(provider: SpoolProvider, spool_id: int) -> ReportedPrintSpool:
        spool = ReportedPrintSpool(
            provider=provider, spool_id=spool_id, catalog_key=catalog_key
        )
        try:
            record = await client.get_spool(spool_id)
        except SpoolmanError:
            return spool
        filament = record.get("filament")
        if not isinstance(filament, dict):
            filament = {}
        for field, value, limit in (
            ("name", filament.get("name") or record.get("name"), 256),
            ("material", filament.get("material"), 128),
            ("color_hex", filament.get("color_hex"), 16),
        ):
            if isinstance(value, str) and len(value) <= limit:
                setattr(spool, field, value)
        return spool

    resolved: dict[SpoolIdentity, ReportedPrintSpool] = {}
    for start in range(0, len(proven), 8):
        batch = proven[start : start + 8]
        rows = await asyncio.gather(*(resolve(*identity) for identity in batch))
        resolved.update(zip(batch, rows, strict=True))
    return resolved
