"""Versioned transactional capture for Statistics, including bulk writes."""

from dataclasses import dataclass

from sqlalchemy import DDL, Connection


@dataclass(frozen=True)
class _Capture:
    kind: str
    fields: str
    source: str = ""
    key: str = "{row}.id"
    where: str = "TRUE"

    def statement(self, row: str, condition: str) -> str:
        key = self.key.format(row=row)
        source = f" FROM {self.source}" if self.source else ""
        return (
            "INSERT INTO analytics_changes (fact_kind, subject_id, revision, applied_revision) "
            f"SELECT DISTINCT '{self.kind}', {key}, 1, 0{source} "
            f"WHERE ({self.where.format(row=row)}) AND ({condition}) ORDER BY 2 "
            "ON CONFLICT (fact_kind, subject_id) "
            "DO UPDATE SET revision = analytics_changes.revision + 1"
        )


_FILE_SCOPE = "deleted_at model_id sha256"
_MODEL_SCOPE = "deleted_at collection_id hash"
_COLLECTION_SCOPE = "deleted_at"
_PRINTER_SCOPE = "deleted_at"
_JOB_SCOPE = "deleted_at dedupe_absorbed_at state printer_id file_id model_id"
_METADATA = (
    "material_type material_brand estimated_time_s filament_weight_g layer_height_mm "
    "nozzle_diameter_mm infill_percent wall_loops support_material nozzle_temperature_c "
    "bed_temperature_c slicer_name slicer_version"
)
_SUMMARY = (
    "samples missed_samples nozzle_peak_c nozzle_mean_c bed_peak_c bed_mean_c "
    "chamber_peak_c chamber_mean_c nozzle_mean_deviation_c bed_mean_deviation_c "
    "nozzle_heatup_seconds bed_heatup_seconds"
)


def _jobs(fields: str, where: str, join: str = "") -> tuple[_Capture, ...]:
    return (
        _Capture("print_job", fields, f"print_jobs{join}", "print_jobs.id", where),
        _Capture(
            "print_telemetry_summary",
            fields,
            f"print_jobs{join} JOIN print_telemetry_summaries AS summaries "
            "ON summaries.print_job_id = print_jobs.id",
            "print_jobs.id",
            where,
        ),
    )


def _artifacts(fields: str, where: str, join: str = "") -> tuple[_Capture, ...]:
    return tuple(
        _Capture(kind, fields, f"files{join}", "files.id", where)
        for kind in ("artifact", "revision")
    )


def _maintenance(kind: str, table: str) -> _Capture:
    return _Capture(kind, _PRINTER_SCOPE, table, "id", "printer_id = {row}.id")


_RULES = {
    "print_jobs": (
        _Capture(
            "print_job",
            f"{_JOB_SCOPE} source printer_name batch_id spool_id spool_filament_id requested_by "
            "created_at started_at finished_at actual_duration_s filament_used_g "
            "filament_g_effective progress dispatch_attempts cost production_cost",
        ),
        _Capture(
            "spool",
            "spool_id spool_name spool_filament_id deleted_at dedupe_absorbed_at",
            key="{row}.spool_id",
            where="{row}.spool_id IS NOT NULL",
        ),
        _Capture(
            "print_telemetry_summary",
            _JOB_SCOPE,
            "print_telemetry_summaries",
            "print_job_id",
            "print_job_id = {row}.id",
        ),
    ),
    "metadata": (
        _Capture(
            "print_job",
            f"file_id {_METADATA}",
            "print_jobs",
            "id",
            "file_id = {row}.file_id",
        ),
    ),
    "printers": (
        _Capture("printer", f"{_PRINTER_SCOPE} name provider"),
        _Capture(
            "print_job",
            f"{_PRINTER_SCOPE} name",
            "print_jobs",
            "id",
            "printer_id = {row}.id",
        ),
        _jobs(_PRINTER_SCOPE, "print_jobs.printer_id = {row}.id")[1],
        _maintenance("maintenance_event", "printer_maintenance_logs"),
        _maintenance("maintenance_window", "printer_maintenance_windows"),
    ),
    "models": (
        _Capture("model", f"{_MODEL_SCOPE} name"),
        *_jobs(_MODEL_SCOPE, "print_jobs.model_id = {row}.id"),
        *_artifacts(_MODEL_SCOPE, "files.model_id = {row}.id"),
    ),
    "collections": (
        _Capture("collection", f"{_COLLECTION_SCOPE} name path parent_id"),
        _Capture(
            "model", _COLLECTION_SCOPE, "models", "id", "collection_id = {row}.id"
        ),
        *_jobs(
            _COLLECTION_SCOPE,
            "models.collection_id = {row}.id",
            " JOIN models ON models.id = print_jobs.model_id",
        ),
        *_artifacts(
            _COLLECTION_SCOPE,
            "models.collection_id = {row}.id",
            " JOIN models ON models.id = files.model_id",
        ),
    ),
    "files": (
        _Capture("artifact", f"{_FILE_SCOPE} file_type size_bytes uploaded_at"),
        _Capture(
            "revision",
            f"{_FILE_SCOPE} file_type version revision_label revision_status is_recommended",
        ),
        *_jobs(f"{_FILE_SCOPE} file_type", "print_jobs.file_id = {row}.id"),
    ),
    "model_tags": (_Capture("model", "model_id tag_id", key="{row}.model_id"),),
    "tags": (
        _Capture("model", "deleted_at", "model_tags", "model_id", "tag_id = {row}.id"),
    ),
    "filament_profiles": (
        _Capture(
            "filament_profile",
            "name material_type material_brand cost_per_kg diameter_mm spoolman_filament_id",
        ),
    ),
    "users": (_Capture("user", "username is_active deleted_at"),),
    "printer_maintenance_logs": (
        _Capture(
            "maintenance_event",
            "printer_id performed_at category counter_value counter_unit deleted_at",
        ),
    ),
    "printer_maintenance_windows": (
        _Capture("maintenance_window", "printer_id starts_at ends_at deleted_at"),
    ),
    "print_telemetry_summaries": (
        _Capture("print_job", f"print_job_id {_SUMMARY}", key="{row}.print_job_id"),
        _Capture(
            "print_telemetry_summary",
            f"print_job_id {_SUMMARY}",
            key="{row}.print_job_id",
        ),
    ),
}
SOURCE_TABLES = frozenset(_RULES)


def _distinct(field: str, postgres: bool) -> str:
    if postgres and field == "production_cost":
        return "to_jsonb(NEW.production_cost) IS DISTINCT FROM to_jsonb(OLD.production_cost)"
    op = "IS DISTINCT FROM" if postgres else "IS NOT"
    return f"NEW.{field} {op} OLD.{field}"


def _statements(rules: tuple[_Capture, ...], action: str, postgres: bool) -> str:
    statements = []
    for rule in rules:
        if action != "update":
            statements.append(
                rule.statement("OLD" if action == "delete" else "NEW", "TRUE")
            )
            continue
        changed = " OR ".join(
            _distinct(field, postgres) for field in rule.fields.split()
        )
        statements.append(rule.statement("NEW", changed))
        # A foreign-key reassignment also invalidates the previous subject.
        moving_key = {
            "spool": "spool_id",
        }.get(rule.kind)
        if "{row}.file_id" in rule.where:
            moving_key = "file_id"
        elif rule.key in {"{row}.model_id", "{row}.print_job_id"}:
            moving_key = rule.key.removeprefix("{row}.")
        if moving_key is not None:
            statements.append(rule.statement("OLD", _distinct(moving_key, postgres)))
    return "; ".join(statements) + ";"


def install(connection: Connection) -> None:
    postgres = connection.dialect.name == "postgresql"
    for table, rules in _RULES.items():
        name = f"ps_statistics_{table}_v2"
        if postgres:
            body = " ".join(
                f"WHEN '{action.upper()}' THEN {_statements(rules, action, postgres)}"
                for action in ("insert", "update", "delete")
            )
            connection.execute(
                DDL(
                    f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                    f"BEGIN CASE TG_OP {body} END CASE; RETURN NULL; END; $$"
                )
            )
            connection.execute(
                DDL(
                    f"CREATE TRIGGER {name} AFTER INSERT OR UPDATE OR DELETE ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {name}()"
                )
            )
        else:
            for action in ("insert", "update", "delete"):
                connection.execute(
                    DDL(
                        f"CREATE TRIGGER {name}_{action} AFTER {action} ON {table} "
                        f"FOR EACH ROW BEGIN {_statements(rules, action, postgres)} END"
                    )
                )


def uninstall(connection: Connection) -> None:
    postgres = connection.dialect.name == "postgresql"
    for table in _RULES:
        name = f"ps_statistics_{table}_v2"
        if postgres:
            connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name} ON {table}"))
            connection.execute(DDL(f"DROP FUNCTION IF EXISTS {name}()"))
        else:
            for action in ("insert", "update", "delete"):
                connection.execute(DDL(f"DROP TRIGGER IF EXISTS {name}_{action}"))
