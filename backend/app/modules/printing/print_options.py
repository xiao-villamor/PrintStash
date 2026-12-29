"""Rank known-good revisions using the printer's stored compatibility and rates."""

from collections import Counter, defaultdict
from collections.abc import Sequence
from decimal import Decimal
from math import isfinite

from printstash_core.gcode import declared_print_artifact_format
from sqlmodel import Session, col, select

from app.db.models import (
    ArtifactMaterialRequirement,
    FilamentProfile,
    File,
    FilePlateMaterialRequirement,
    FileRevisionStatus,
    FileType,
    Metadata,
    Printer,
)
from app.db.scopes import live
from app.modules.administration import runtime_config
from app.modules.derivatives.sliced_reads import plate_metadata
from app.modules.media.sliced_gcode import is_container
from app.modules.printing import materials
from app.modules.printing.costing import cost_profiles, filament_rate_for_job
from app.modules.printing.native_dispatch import effective_capabilities
from app.modules.printing.printer_names import FleetMachines, MachineFit
from app.modules.printing.printer_provider import (
    CapabilityLookup,
    capabilities_for_provider,
    routing_capabilities,
)
from app.modules.printing.production_costing import printer_hourly_cost
from app.schemas.feed_assignments import PlateFilamentRead
from app.schemas.plates import GcodePlateMetadata
from app.schemas.print_options import (
    MaterialCostSource,
    PrintCostBasis,
    PrintOption,
    PrintOptionExclusion,
    PrintOptionsRead,
)


def _material_estimate(
    metadata: Metadata | GcodePlateMetadata,
    profiles: list[FilamentProfile],
    requirements: Sequence[ArtifactMaterialRequirement | FilePlateMaterialRequirement],
) -> tuple[Decimal, MaterialCostSource] | None:
    grams = metadata.filament_weight_g
    if len(requirements) == 1 and grams is not None and isfinite(grams) and grams >= 0:
        rate = filament_rate_for_job(profiles, metadata, None)
        if rate is not None and isfinite(rate) and rate >= 0:
            return Decimal(str(grams)) * Decimal(str(rate)) / 1000, "filament_profile"
    cost = metadata.filament_cost
    if cost is not None and isfinite(cost) and cost >= 0:
        return Decimal(str(cost)), "slicer"
    return None


def _is_for_another(
    machines: FleetMachines, metadata: Metadata | None, printer: Printer
) -> bool:
    assert printer.id is not None
    sliced_for = metadata.printer_model if metadata is not None else None
    return machines.fit(sliced_for, printer.id) is MachineFit.OTHER


def print_options(
    session: Session,
    model_id: int,
    printer: Printer,
    *,
    design_version_id: int | None,
    cost_basis: PrintCostBasis,
    limit: int,
    plate_index: int | None = None,
    capabilities: CapabilityLookup = capabilities_for_provider,
) -> PrintOptionsRead:
    """Rank one Design Version's known-good Revisions for *printer*."""
    assert printer.id is not None
    known_good = (
        live(File),
        File.model_id == model_id,
        File.design_version_id == design_version_id,
        File.file_type == FileType.GCODE,
        File.revision_status == FileRevisionStatus.KNOWN_GOOD,
    )
    revisions = session.exec(
        select(File, Metadata)
        .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
        .where(*known_good)
    ).all()
    requirements: dict[int, list[ArtifactMaterialRequirement]] = defaultdict(list)
    for requirement in session.exec(
        select(ArtifactMaterialRequirement)
        .join(File, col(File.id) == col(ArtifactMaterialRequirement.file_id))
        .where(*known_good)
        .order_by(col(ArtifactMaterialRequirement.tool_index))
    ):
        requirements[requirement.file_id].append(requirement)
    state = materials.read_material_state(session, printer.id)
    machines = FleetMachines.read(session)
    rates = cost_profiles(session)
    hourly = printer_hourly_cost(session, printer)
    provider = routing_capabilities(capabilities, printer.provider)
    if provider is not None:
        provider = effective_capabilities(printer, provider)
    excluded: Counter[PrintOptionExclusion] = Counter()
    options: list[tuple[Decimal, PrintOption]] = []

    for artifact, metadata in revisions:
        assert artifact.id is not None
        artifact_format = declared_print_artifact_format(artifact.original_filename)
        if not (
            provider is not None
            and provider.can_upload
            and provider.can_start
            and provider.accepts_format(artifact_format)
        ):
            excluded["format_unsupported"] += 1
            continue
        selected_index = None
        single_plate = False
        estimate_metadata: Metadata | GcodePlateMetadata | None = metadata
        if is_container(artifact):
            plates = plate_metadata(session, artifact)
            single_plate = len(plates) == 1
            if plate_index is not None:
                plates = [plate for plate in plates if plate.number == plate_index]
            if len(plates) != 1:
                excluded["plate_selection_required"] += 1
                continue
            selected_index, estimate_metadata = plates[0].number, plates[0].metadata
        needs = (
            requirements[artifact.id]
            if selected_index is None
            else materials.material_requirements(session, artifact.id, selected_index)
        )
        # A previously enriched single plate may still have its pre-upgrade
        # requirements on the Artifact until the recipe is regenerated.
        if not needs and single_plate:
            needs = requirements[artifact.id]
        nozzle = (
            estimate_metadata.nozzle_diameter_mm
            if estimate_metadata is not None
            else None
        )
        fit = materials.compatibility_for_material_state(needs, nozzle, state)
        if fit.verdict == "mismatch" or _is_for_another(machines, metadata, printer):
            excluded["compatibility_mismatch"] += 1
            continue
        if (
            fit.verdict != "compatible"
            or nozzle is None
            or not needs
            or any(not requirement.material_type for requirement in needs)
        ):
            excluded["compatibility_unknown"] += 1
            continue
        if estimate_metadata is None:
            excluded["cost_unknown"] += 1
            continue
        material = _material_estimate(estimate_metadata, rates, needs)
        seconds = estimate_metadata.estimated_time_s
        machine = (
            hourly * seconds / 3600
            if hourly is not None and seconds is not None and seconds >= 0
            else None
        )
        if material is None or (
            cost_basis == "machine_and_material" and machine is None
        ):
            excluded["cost_unknown"] += 1
            continue
        material_cost, source = material
        price = material_cost
        if cost_basis == "machine_and_material":
            assert machine is not None
            price += machine
        options.append(
            (
                price,
                PrintOption(
                    file_id=artifact.id,
                    filename=artifact.original_filename,
                    plate_index=selected_index,
                    estimated_time_s=seconds,
                    filament_g=estimate_metadata.filament_weight_g,
                    material_source=source,
                    material_cost=float(round(material_cost, 4)),
                    machine_cost=float(round(machine, 4))
                    if machine is not None
                    else None,
                    estimated_cost_per_run=float(round(price, 4)),
                    color_advisories=fit.color_advisories,
                    filaments=[
                        PlateFilamentRead.model_validate(row.model_dump())
                        for row in needs
                        if isinstance(row, FilePlateMaterialRequirement)
                    ],
                ),
            )
        )

    options.sort(key=lambda row: (row[0], row[1].file_id))
    return PrintOptionsRead(
        model_id=model_id,
        design_version_id=design_version_id,
        printer_id=printer.id,
        printer_status=printer.status,
        currency=runtime_config.currency(session),
        cost_basis=cost_basis,
        known_good_revisions=len(revisions),
        matching_revisions=len(options),
        excluded=dict(excluded),
        options=[option for _, option in options[:limit]],
    )
