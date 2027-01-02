from collections import Counter

from app.core.errors import ErrorKind, OperationError
from app.schemas.slicing import (
    ObjectChange,
    ObjectField,
    PlateObject,
    SliceComparison,
    SlicePlan,
    SliceStatus,
)

type _Source = tuple[int, int, int, str, str] | str


type _Placement = tuple[_Source, tuple[float, float, float, float, float, float]]


def _assignments(plan: SlicePlan) -> tuple[_Placement, ...]:
    artifact = (
        plan.model_id,
        plan.design_version_id,
        plan.source_file_id,
        plan.source_sha256,
    )

    def source_key(index: int) -> _Source:
        if plan.project is not None:
            return (*artifact, plan.project.parts[index])
        return (
            (*artifact, plan.source_sha256)
            if index == 0
            else plan.extras[index - 1].sha256
        )

    return tuple(
        (
            source_key(obj.source),
            (obj.x, obj.y, obj.rx, obj.ry, obj.rz, obj.scale),
        )
        for obj in plan.configuration.objects
    )


def _matches(
    before: tuple[_Placement, ...], after: tuple[_Placement, ...]
) -> dict[int, int]:
    remaining = dict(enumerate(before))
    pairs: dict[int, int] = {}
    for current, placement in enumerate(after):
        for previous, candidate in remaining.items():
            if candidate == placement:
                pairs[current] = previous
                del remaining[previous]
                break
    for current, (source, _) in enumerate(after):
        if current in pairs:
            continue
        candidates = [i for i, (original, _) in remaining.items() if original == source]
        if candidates:
            previous = current if current in candidates else candidates[0]
            pairs[current] = previous
            del remaining[previous]
    return pairs


def _changed_fields(left: PlateObject, right: PlateObject) -> tuple[ObjectField, ...]:
    before, after = dict(left.overrides or {}), dict(right.overrides or {})
    changed = [
        ObjectField(key)
        for key in dict.fromkeys((*before, *after))
        if before.get(key) != after.get(key)
    ]
    if left.filament != right.filament:
        changed.append(ObjectField.FILAMENT)
    if left.supports != right.supports:
        changed.append(ObjectField.SUPPORTS)
    if left.colors != right.colors:
        changed.append(ObjectField.COLORS)
    if left.modifiers != right.modifiers:
        changed.append(ObjectField.MODIFIERS)
    return tuple(changed)


def compare(left: SliceStatus, right: SliceStatus) -> SliceComparison:
    before, after = left.result, right.result
    if before is None or after is None:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    first, second = left.plan.configuration, right.plan.configuration
    left_objects, right_objects = _assignments(left.plan), _assignments(right.plan)
    initial = first.settings.model_dump(exclude={"expert"})
    final = second.settings.model_dump(exclude={"expert"})
    initial.update(left.plan.profile.expert_defaults or {})
    final.update(right.plan.profile.expert_defaults or {})
    initial.update(first.settings.expert or {})
    final.update(second.settings.expert or {})
    cost_delta = None
    if (
        before.cost.total is not None
        and after.cost.total is not None
        and before.cost.currency == after.cost.currency
    ):
        cost_delta = round(after.cost.total - before.cost.total, 6)
    left_selection, right_selection = left.plan.selection(), right.plan.selection()
    same_materials = (
        first.filaments == second.filaments
        and first.printer_id == second.printer_id
        and first.feed_id == second.feed_id
        and first.spool_id == second.spool_id
        and first.filament_profile_id == second.filament_profile_id
        and left_selection.target == right_selection.target
        and left_selection.additional_materials == right_selection.additional_materials
    )
    weights = None
    if (
        same_materials
        and first.filaments
        and len(first.filaments)
        == len(before.filament_grams)
        == len(after.filament_grams)
    ):
        weights = tuple(
            round(b - a, 6)
            for a, b in zip(before.filament_grams, after.filament_grams, strict=True)
        )
    return SliceComparison(
        filament_grams_delta=weights,
        left=left,
        right=right,
        changed_settings=tuple(
            key
            for key in dict.fromkeys((*initial, *final))
            if initial.get(key) != final.get(key)
        ),
        changed_objects=tuple(
            ObjectChange(
                number=current + 1,
                previous_number=previous + 1 if previous != current else None,
                fields=fields,
            )
            for current, previous in sorted(
                _matches(left_objects, right_objects).items()
            )
            if (
                fields := _changed_fields(
                    first.objects[previous], second.objects[current]
                )
            )
        ),
        source_changed={source for source, _ in left_objects}
        != {source for source, _ in right_objects},
        profile_changed=(
            left.plan.engine != right.plan.engine
            or left.plan.profile != right.plan.profile
            or not same_materials
        ),
        placement_changed=Counter(left_objects) != Counter(right_objects),
        seconds_delta=after.seconds - before.seconds,
        grams_delta=round(after.grams - before.grams, 6),
        cost_delta=cost_delta,
    )
