"""Counts by the model, printer and slicer material of a terminal print."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PrintCombination:
    model_id: int
    printer_id: int
    material_type: str


@dataclass(frozen=True)
class CombinationOutcomes:
    completed: int
    failed: int
    cancelled: int


_COMBO_KEYS = "model_id, printer_id, material_type"
_KNOWN_COMBO = (
    "model_id IS NOT NULL AND printer_id IS NOT NULL AND material_type IS NOT NULL"
)
_DUCK_COUNTS = ", ".join(
    f"count(*) FILTER (WHERE state = '{state}') AS {state}"
    for state in ("completed", "failed", "cancelled")
)

CLICKHOUSE_COMBO_CUBE = f"""
    SELECT {_COMBO_KEYS},
           sumIf(sign, state = 'completed') AS completed,
           sumIf(sign, state = 'failed') AS failed,
           sumIf(sign, state = 'cancelled') AS cancelled
"""
CLICKHOUSE_COMBO_GROUPS = f"GROUP BY {_COMBO_KEYS}"


def duck_build_outcomes(engine) -> None:
    engine.execute("DROP TABLE IF EXISTS combo_outcomes")
    engine.execute(f"""
        CREATE TABLE combo_outcomes AS
        SELECT {_COMBO_KEYS}, {_DUCK_COUNTS}
        FROM print_job WHERE {_KNOWN_COMBO} AND state IS NOT NULL GROUP BY {_COMBO_KEYS}
    """)
    engine.execute(f"ALTER TABLE combo_outcomes ADD PRIMARY KEY ({_COMBO_KEYS})")


def duck_affected_combos(engine, ids: list[int]) -> set[tuple[int, int, str]]:
    return set(
        engine.execute(
            f"SELECT DISTINCT {_COMBO_KEYS} FROM print_job "
            f"WHERE id IN (SELECT unnest(?::BIGINT[])) AND {_KNOWN_COMBO}",
            [ids],
        ).fetchall()
    )


def duck_refresh_outcomes(engine, keys: set[tuple[int, int, str]]) -> None:
    if not keys:
        return
    bindings = [field for key in sorted(keys) for field in key]
    values = ", ".join("(?, ?, ?)" for _ in keys)
    engine.execute(
        f"DELETE FROM combo_outcomes WHERE ({_COMBO_KEYS}) IN (SELECT * FROM (VALUES {values}))",
        bindings,
    )
    engine.execute(
        f"""
        INSERT INTO combo_outcomes
        SELECT jobs.model_id, jobs.printer_id, jobs.material_type, {_DUCK_COUNTS}
        FROM print_job AS jobs
        JOIN (VALUES {values}) AS keys({_COMBO_KEYS}) USING ({_COMBO_KEYS})
        WHERE jobs.state IS NOT NULL
        GROUP BY jobs.model_id, jobs.printer_id, jobs.material_type
        """,
        bindings,
    )


def duck_combination_outcomes(engine, combo: PrintCombination) -> CombinationOutcomes:
    result = engine.execute(
        "SELECT completed, failed, cancelled FROM combo_outcomes "
        "WHERE model_id = ? AND printer_id = ? AND material_type = ?",
        [combo.model_id, combo.printer_id, combo.material_type],
    ).fetchone()
    return CombinationOutcomes(*result) if result else CombinationOutcomes(0, 0, 0)


def clickhouse_combination_outcomes(
    client, combo: PrintCombination
) -> CombinationOutcomes:
    result = client.query(
        f"""
        {CLICKHOUSE_COMBO_CUBE} FROM analytics_print_job
        WHERE model_id = %(model)s AND printer_id = %(printer)s AND material_type = %(material)s
        {CLICKHOUSE_COMBO_GROUPS}
        """,
        parameters={
            "model": combo.model_id,
            "printer": combo.printer_id,
            "material": combo.material_type,
        },
    ).result_rows
    return (
        CombinationOutcomes(*result[0][3:]) if result else CombinationOutcomes(0, 0, 0)
    )
