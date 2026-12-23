# Database

For a new or changed query shape, follow [database performance and scale tests](database-performance.md).

Read before any schema change, migration, or query that touches soft-deleted rows.
SQLite is the default installation and PostgreSQL is optional, so every rule here
has to hold on both.

Table models use Pydantic's `NaiveDatetime` to keep storing UTC timestamps
without offsets. SQLModel maps plain `datetime` to timezone-aware storage.

## The regular workflow: changing the schema

You edit the generated file and never author the DDL. From `backend/`:

```bash
# 1. Change the model in app/db/models/. `create_all` builds new installations from it.

# 2. Generate against a disposable database at head.
export VAULT_DB_URL="sqlite:///$(mktemp -d)/gen.db"
uv run alembic upgrade head
uv run alembic revision --autogenerate -m "add model.notes"

# 3. Read and edit alembic/versions/<rev>_add_model_notes.py.

# 4. Round-trip it, and render it as an operator would review it.
uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head
VAULT_DB_URL=postgresql+psycopg://unused/unused uv run alembic upgrade <prev>:head --sql

# 5. Test the behaviour the column exists for, and the migration itself if it
#    rebuilds a table or touches rows.
./scripts/test.sh fast tests/integration/db/migrations tests/repo/test_migration_patterns.py -q
```

The parity tests fail if autogenerate against the chain would emit anything, so the
file should hold only your change. One nullable column is one `add_column`. If the
file is bigger, something drifted: read the extra operations before deleting them.

A new foreign key, constraint, nullability or type change also needs the steps in
[Repair before you constrain](#repair-before-you-constrain), because SQLite
rebuilds the table.

### Edit what it generated

- **Write the docstring**: what the migration is for and what it assumes about the
  data it will meet.
- **Add the data work.** Autogenerate compares schemas and knows nothing about rows:
  repairs, backfills and their verification are hand-added.
- **Guard connection reads** with `if op.get_context().as_sql: return`, and use
  `op.execute` for statements that must appear in the `--sql` output.

| You see | Check |
| --- | --- |
| `add_column` + `remove_column`, same table | is it a rename? See below |
| `alter_column(..., server_default=None)` | the default is dropped: a raw `INSERT` omitting the column will fail |
| `alter_column(..., type_=...)` or a new CHECK | every stored value must satisfy it. Repair first |
| `alter_column(..., nullable=False)` | any row holding NULL fails the rebuild. Backfill first |
| `drop_index` + `create_index`, same name | a definition change, usually the `unique` flag |
| `drop_constraint` + `create_foreign_key`, same name | an `ondelete` or target change: decide the direction |

Triggers and views are not compared, except the library contract triggers that
`app/db/library_contracts_autogen.py` registers.

### A repair with no schema change

`--autogenerate` writes no file when the models and the database agree. Create the
revision without it, then write the data work:

```bash
uv run alembic revision -m "repair collection paths below a renamed folder"
```

Its test upgrades a database that holds the broken rows, and checks rows that were
already right.

### A rename looks like a deletion

Autogenerate compares two states, so a renamed column arrives as a drop and an add,
and shipping that destroys the data. `env.py` refuses to write a migration that
drops and adds columns in the same table.

- **It is a rename.** Create the revision without `--autogenerate` and write
  `op.alter_column("tags", "name", new_column_name="label")` **outside** a batch
  block, so SQLite renames in place. Then confirm `--autogenerate` emits nothing.
- **It is a drop plus an unrelated add.** Name it before the subcommand:
  `uv run alembic -x allow_column_drop=tags.name revision --autogenerate -m "…"`
  (comma-separated for several). The acknowledgement is written into the
  migration's message.
- **You are not sure.** Read what uses the column first. A downgrade cannot bring
  the data back.

A table rename and splitting a column are equally invisible, and the hook does not
catch them.

## Migration rules

1. **Autogenerate the DDL.** Never author `op.create_foreign_key`,
   `op.alter_column` or `op.create_index` from scratch. `render_as_batch=True` only
   shapes what autogenerate writes: a hand-typed constraint operation fails on
   SQLite. A rename is the one exception.
2. **Never touch a merged migration.** Self-hosters have run it. Fix it forward with
   a new revision.
3. **Never guard a constraint operation on the dialect.** `if not is_sqlite:` around
   `op.create_foreign_key` gives two installations two schemas. Use
   `op.batch_alter_table`. `tests/repo/test_migration_patterns.py` enforces it.
4. **Every migration ships with a test that runs it**, in
   `tests/integration/db/migrations/`. The one exception is a plain nullable column,
   which the parity tests cover. A generated `drop_column` rebuilds the table too.

### SQLite rebuilds the table for a constraint

SQLite's `ALTER TABLE` can rename a table or column, and add or drop a column.
Every constraint or type change, and every new foreign-key column, rebuilds the
table through `op.batch_alter_table`. The rebuild takes about 10 ms per 10,000
rows, so table size is not a reason to avoid a foreign key.

The rebuild drops the original table, which fails while another table references it
and enforcement is on. Alembic's engine leaves foreign keys off. If a migration
sets the pragma itself, it does so outside a transaction, because SQLite ignores
`PRAGMA foreign_keys` while one is open.

- **Reflection** (the default) keeps the shape the database has and applies only the
  named operations. Use it to change one thing.
- **`copy_from=<Table>`** makes the table become the definition you pass. Use it
  when one table must reach a known shape, or reflection misses something. Define
  the `Table` literally in the migration file, never imported from the models.

A SQLite migration that reflects cannot render with `--sql`.
`test_offline_sqlite_is_unavailable_while_batch_mode_reflects` records that
decision.

### Enum columns: TEXT and a CHECK constraint

Never a database-native enum (`sa.Enum(native_enum=True)`, PostgreSQL `CREATE
TYPE … AS ENUM`): adding a value is awkward inside a migration's transaction and
impossible to undo, and SQLite has no such type. Declare an enum column with
`app.db.enum_columns`:

```python
from app.db.enum_columns import EnumText, enum_check

class Job(SQLModel, table=True):
    __table_args__ = (enum_check("kind", JobKind),)
    kind: JobKind = Field(sa_column=Column(EnumText(JobKind), nullable=False))
```

`EnumText` binds and loads the enum's members only (an unknown stored value raises
on read). `enum_check` is the named constraint `ck_<table>_<column>_values`. A
registered comparator makes **adding or removing a member an ordinary autogenerated
migration**. Before removing a member, repair the rows that hold it.

### Constraint names

Batch mode alters a constraint by name, so an anonymous one cannot be altered on
SQLite. `SQLModel.metadata` carries a `naming_convention`
(`app/db/models/base.py`) that names every foreign key, primary key and
`Field(index=True)`. `tests/repo/test_schema_ddl.py::TestConstraintNaming` guards
it.

### Repair before you constrain

SQLite adds a constraint without validating existing rows, so a violation waits
until something touches the row. A constraint migration has three parts, in this
order:

1. **Repair.** Null or fix the references that point at rows which are not there.
2. **Constrain**, in batch mode.
3. **Verify only what you added.** `PRAGMA foreign_key_check` reports every old
   violation in the database and would turn an unrelated one into a failed upgrade.
   Ask the question the repair asked, per constraint you added, and expect no rows.

`eb8435c9400e_add_missing_audit_foreign_keys.py` is a worked example.

## Two paths to `head`, one schema

| State | What `run_migrations` does |
| --- | --- |
| No tables | `create_all` from the models, then `stamp head` |
| Has `alembic_version` | `upgrade head`, pending migrations only |
| Tables, no version | adopts only if the schema matches the models exactly, and fails closed otherwise |

A fresh installation never replays the chain and an upgraded one never runs
`create_all`, so both must reach the same schema.
`tests/integration/db/migrations/test_models_versus_chain.py` holds them there.
When they disagree, converge toward the models unless the models are the ones
lagging, and say which way you went. If a server default is wanted, add it to the
model.

## Deleting a row means knowing its children

`foreign_keys=ON` is a production pragma and most foreign keys here have no
`ondelete`, so a parent delete with a child still pointing at it **fails**. Before
writing a delete path, list what references the row:

```bash
uv run python -c "
from sqlmodel import SQLModel
import app.db.models  # noqa
for t in SQLModel.metadata.sorted_tables:
    for fk in t.foreign_key_constraints:
        for e in fk.elements:
            if e.column.table.name == 'files':
                print(f'{t.name}.{e.parent.name} ondelete={fk.ondelete}')
"
```

Handle every one: delete it, null it if the column is nullable, or let
`ondelete=CASCADE` do it. A database cascade removes the row without SQLAlchemy
knowing, so delete the child through the session, flush, then delete the parent.

## Queries

- **Soft-deleted rows go through `app.db.scopes`**: `live(Model)` and
  `trashed(Model)`, never a hand-written `deleted_at.is_(None)`.
- **Sessions come from `get_session_factory()`**, never a module-level engine. The
  test suite and other deployments replace that seam.
- **Writes from worker threads use their own session.** A write that lands after
  the caller has read can overwrite a terminal state with a stale snapshot.
