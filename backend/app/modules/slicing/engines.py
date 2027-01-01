"""A common entry point for provider discovery and admission."""

from app.core.errors import OperationError
from app.schemas.slicing import (
    BROWSER_ENGINE_ID,
    SlicingEngines,
    UnavailableSliceEngine,
)

from . import browser_runtime, provider


def discover() -> SlicingEngines:
    if not browser_runtime.enabled():
        return provider.engines()
    try:
        local = provider.engines()
    except OperationError as exc:
        if exc.code not in {
            "slicing_unavailable",
            "slicing_registry_invalid",
            "slicing_timeout",
            "slicing_failed",
        }:
            raise
        # A broken local provider cannot make another installed runtime disappear.
        local = SlicingEngines(
            engines=(),
            enabled=True,
            unavailable=(
                UnavailableSliceEngine(
                    id="orca", label="OrcaSlicer", execution="server"
                ),
            ),
        )
    try:
        browser = browser_runtime.catalog().identity
    except OperationError as exc:
        if exc.code not in {"slicing_browser_invalid", "slicing_unavailable"}:
            raise
        unavailable = UnavailableSliceEngine(
            id=BROWSER_ENGINE_ID, label="Muon3D", execution="browser"
        )
        return SlicingEngines(
            enabled=True,
            engines=local.engines,
            unavailable=(*local.unavailable, unavailable),
        )
    return SlicingEngines(
        enabled=True, engines=(*local.engines, browser), unavailable=local.unavailable
    )


def catalog(engine_id: str, *, display: bool = False) -> provider.Catalog:
    if engine_id == BROWSER_ENGINE_ID:
        return browser_runtime.catalog()
    return provider.discovery(engine_id) if display else provider.catalog(engine_id)


def require_enabled() -> None:
    if not browser_runtime.enabled():
        provider.require_enabled()
