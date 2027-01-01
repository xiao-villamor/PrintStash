from app.core.errors import ErrorKind, OperationError
from app.schemas.slicing import SliceComparison, SlicePlan, SliceStatus

type _Source = tuple[int, int, int, str] | str


def _assignments(plan: SlicePlan) -> tuple[tuple[_Source, dict[str, object]], ...]:
    artifact = (
        plan.model_id,
        plan.design_version_id,
        plan.source_file_id,
        plan.source_sha256,
    )
    return tuple(
        (
            artifact if obj.source == 0 else plan.extras[obj.source - 1].sha256,
            obj.model_dump(exclude={"source"}),
        )
        for obj in plan.configuration.objects
    )


def compare(left: SliceStatus, right: SliceStatus) -> SliceComparison:
    before, after = left.result, right.result
    if before is None or after is None:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    first, second = left.plan.configuration, right.plan.configuration
    left_objects, right_objects = _assignments(left.plan), _assignments(right.plan)
    initial = first.settings.model_dump()
    final = second.settings.model_dump()
    cost_delta = None
    if (
        before.cost.total is not None
        and after.cost.total is not None
        and before.cost.currency == after.cost.currency
    ):
        cost_delta = round(after.cost.total - before.cost.total, 6)
    return SliceComparison(
        left=left,
        right=right,
        changed_settings=tuple(key for key in initial if initial[key] != final[key]),
        source_changed={source for source, _ in left_objects}
        != {source for source, _ in right_objects},
        profile_changed=(
            left.plan.engine != right.plan.engine
            or left.plan.profile != right.plan.profile
            or first.printer_id != second.printer_id
            or first.feed_id != second.feed_id
            or first.filament_profile_id != second.filament_profile_id
            or left.plan.selection().target != right.plan.selection().target
        ),
        placement_changed=left_objects != right_objects,
        seconds_delta=after.seconds - before.seconds,
        grams_delta=round(after.grams - before.grams, 6),
        cost_delta=cost_delta,
    )
