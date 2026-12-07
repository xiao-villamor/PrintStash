"""Inventory lookup keys on fresh SQLite and PostgreSQL schemas as Markdown."""

from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine, inspect

from app.db.migrate import run_migrations
from tests.containers import fresh_postgres_database, shutdown_containers


def catalog(url: str):
    run_migrations(url)
    engine = create_engine(url)
    schema = inspect(engine)
    out = {}
    try:
        for table in sorted(schema.get_table_names()):
            keys = {}
            primary = schema.get_pk_constraint(table)["constrained_columns"]
            if primary:
                keys["primary"] = (tuple(primary), "PK", "")
            for unique in schema.get_unique_constraints(table):
                keys[unique["name"]] = (tuple(unique["column_names"]), "UNIQUE", "")
            for index in schema.get_indexes(table):
                if index.get("duplicates_constraint"):
                    continue
                columns = tuple(col or "<expression>" for col in index["column_names"])
                options = index.get("dialect_options", {})
                condition = str(options.get(engine.name + "_where", ""))
                keys[index["name"]] = (
                    columns,
                    "UNIQUE" if index["unique"] else "index",
                    condition,
                )
            foreign = [
                tuple(f["constrained_columns"]) for f in schema.get_foreign_keys(table)
            ]
            out[table] = (keys, foreign)
    finally:
        engine.dispose()
    return out


def render(catalogs):
    print("## Installed index inventory\n")
    print(
        "Fresh schemas from the same models and migration chain. Each table lists SQLite key columns, including primary keys and enforcing UNIQUE constraints. A predicate identifies a partial index. The last column flags foreign keys without an unconditional leading lookup key and proper-prefix overlaps for review. PostgreSQL-only keys are listed separately. A short key alongside a wider key can still reduce pages, support a different constraint or serve a measured read.\n"
    )
    print(
        "| Table | SQLite keys in order | Review candidates / PostgreSQL differences |\n|---|---|---|"
    )
    for table in sorted(set(catalogs["sqlite"]) | set(catalogs["postgresql"])):
        keys, foreign = catalogs["sqlite"].get(table, ({}, []))
        pg, _ = catalogs["postgresql"].get(table, ({}, []))

        def label(value):
            columns, kind, predicate = value
            return (
                kind
                + "("
                + ", ".join(columns)
                + ")"
                + (" WHERE " + predicate if predicate else "")
            )

        notes = []
        complete = {
            cols
            for cols, kind, condition in keys.values()
            if not condition and "<expression>" not in cols
        }
        for fk in sorted(foreign):
            if not any(cols[: len(fk)] == fk for cols in complete):
                notes.append("FK " + ", ".join(fk))
        for cols in sorted(complete):
            if any(
                len(wider) > len(cols) and wider[: len(cols)] == cols
                for wider in complete
            ):
                notes.append("prefix " + ", ".join(cols))
        groups = defaultdict(list)
        for name, (columns, _, predicate) in keys.items():
            groups[columns, predicate].append(name)
        for names in groups.values():
            if len(names) > 1:
                notes.append("equal key " + "/".join(str(n) for n in names))
        # Compare indexed columns and uniqueness. Predicate spellings differ by dialect.
        signatures = {(c, k, bool(p)) for c, k, p in keys.values()}
        others = [
            label(v) for v in pg.values() if (v[0], v[1], bool(v[2])) not in signatures
        ]
        if others:
            notes.append("PostgreSQL: " + ", ".join(others))
        print(
            f"| {table} | {' / '.join(label(v) for v in keys.values()) or '—'} | {' / '.join(notes) or '—'} |"
        )


if __name__ == "__main__":
    try:
        with TemporaryDirectory() as tmp:
            render(
                {
                    "sqlite": catalog(f"sqlite:///{Path(tmp) / 'catalog.db'}"),
                    "postgresql": catalog(fresh_postgres_database("index_catalog")),
                }
            )
    finally:
        shutdown_containers()
