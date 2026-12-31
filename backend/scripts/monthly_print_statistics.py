"""Export monthly printer totals as JSON from a local DuckDB snapshot."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import make_url
from sqlalchemy.engine import Engine
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlmodel import Session, create_engine

from app.core.config import settings
from app.db.url import normalize_database_url


def _source_engine() -> Engine:
    source = make_url(normalize_database_url(settings.db_url))
    if source.get_backend_name() == "sqlite":
        database = source.database
        if database is None or database in ("", ":memory:"):
            raise ArgumentError("The export requires an on-disk SQLite vault")
        if source.query.get("uri") != "true":
            source = source.set(database=Path(database).resolve().as_uri())
        source = source.update_query_dict({"uri": "true", "mode": "ro"})
    return create_engine(source, hide_parameters=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        from duckdb import Error as DuckDBError
    except ModuleNotFoundError as exc:
        if exc.name != "duckdb":
            raise
        parser.error("install the analytics extra with uv sync --extra analytics")

    from app.modules.analytics.monthly_prints import monthly_printer_totals

    engine = None
    try:
        engine = _source_engine()
        with Session(engine) as session:
            totals = monthly_printer_totals(session)
    except SQLAlchemyError, DuckDBError, ValueError:
        parser.exit(
            1, "Could not read the configured vault or build the DuckDB report.\n"
        )
    finally:
        if engine is not None:
            engine.dispose()

    print(
        json.dumps(
            [asdict(row) for row in totals], default=lambda value: value.isoformat()
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
