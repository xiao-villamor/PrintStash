"""Design Versions: per-Model design history, source identities and scoped recommendation.

Adds ``design_versions`` (immutable design states), ``design_version_parents``
(append-only ancestry; composite foreign keys keep every edge in one Model and
``parent_version_id < version_id`` forbids cycles) and ``design_source_hashes``
(the single table ingestion resolves a source digest through).

Existing data, assumed to be any installation upgraded through ``b261c83808ab``:

* Every Model that owns an Artifact, live or trashed, gets version 1 with origin
  ``migrated``. Before this revision no path added different geometry to an
  existing Model, so that version is the Model's one design state. A Model with
  several distinct source files keeps all of them in it; no ancestry is invented
  from upload order or file names.
* Every Artifact moves into that version, which becomes the Model's active
  version. The next version number is 2.
* Each Model's creation key (``models.hash``) is recorded as a source identity
  of its version 1, or of no version yet when the Model has no Artifact.
* Existing share links are pinned to that version, so a later upload or a later
  activation never appears on a link created before it.
* The recommended G-code index moves from ``files(model_id)`` to
  ``files(design_version_id)``. With one version per Model the existing markers
  already satisfy it.

Downgrade keeps one recommended Revision per Model (the active version's, else
the newest) before restoring the per-Model index, then drops the history.

Revision ID: 6095e19284ad
Revises: b261c83808ab
Create Date: 2026-12-17 10:45:54.994197
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import context, op

revision: str = "6095e19284ad"
down_revision: Union[str, Sequence[str], None] = "b261c83808ab"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_RECOMMENDED_SQLITE = "file_type = 'GCODE' AND is_recommended = 1 AND deleted_at IS NULL"
_RECOMMENDED_POSTGRESQL = (
    "file_type = 'GCODE' AND is_recommended IS TRUE AND deleted_at IS NULL"
)


_REBUILT = ("files", "models", "share_links")


class _SQLiteRebuild:
    """Rebuild tables on SQLite without losing the triggers they carry.

    Batch mode replaces a table, which drops the triggers defined on it, and a
    rename would otherwise re-validate every trigger body that names it while
    the table is briefly absent. The triggers are captured verbatim, in their
    creation order, and recreated after the rebuild, so whichever contract
    versions an installation has stay exactly as they were.
    """

    def __init__(self, bind) -> None:
        self.bind = bind
        self.sqlite = bind.dialect.name == "sqlite"
        self.triggers: list[tuple[str, str]] = []

    def __enter__(self) -> "_SQLiteRebuild":
        if not self.sqlite:
            return self
        placeholders = ", ".join(f"'{table}'" for table in _REBUILT)
        self.triggers = [
            (name, sql)
            for name, sql in self.bind.exec_driver_sql(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' "
                f"AND tbl_name IN ({placeholders}) ORDER BY rowid"
            )
        ]
        for name, _sql in self.triggers:
            self.bind.exec_driver_sql(f'DROP TRIGGER "{name}"')
        self.bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
        self.bind.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        return self

    def __exit__(self, *_exc) -> None:
        if not self.sqlite:
            return
        self.bind.exec_driver_sql("PRAGMA legacy_alter_table=OFF")
        for _name, sql in self.triggers:
            self.bind.exec_driver_sql(sql)


def _verify(bind) -> None:
    """Scoped checks over exactly the references this revision adds."""
    unassigned = bind.execute(
        sa.text(
            """
            SELECT COUNT(*) FROM files
            WHERE design_version_id IS NULL
               OR NOT EXISTS (
                   SELECT 1 FROM design_versions dv
                   WHERE dv.id = files.design_version_id
                     AND dv.model_id = files.model_id
               )
            """
        )
    ).scalar_one()
    if unassigned:
        raise RuntimeError(f"{unassigned} Artifacts have no Design Version")
    foreign_active = bind.execute(
        sa.text(
            """
            SELECT COUNT(*) FROM models
            WHERE active_design_version_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM design_versions dv
                  WHERE dv.id = models.active_design_version_id
                    AND dv.model_id = models.id
              )
            """
        )
    ).scalar_one()
    if foreign_active:
        raise RuntimeError(f"{foreign_active} Models point at a foreign version")


def upgrade() -> None:
    op.create_table(
        "design_versions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("model_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=128), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("archived_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "origin IN ('created', 'migrated')",
            name=op.f("ck_design_versions_origin_values"),
        ),
        sa.CheckConstraint(
            "number >= 1", name=op.f("ck_design_versions_number_positive")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_design_versions_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["models.id"],
            name=op.f("fk_design_versions_model_id_models"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_design_versions")),
        sa.UniqueConstraint("model_id", "id", name="uq_design_versions_model_id"),
        sa.UniqueConstraint(
            "model_id", "number", name="uq_design_versions_model_number"
        ),
    )
    op.create_table(
        "design_source_hashes",
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.Integer(), nullable=False),
        sa.Column("design_version_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["model_id", "design_version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_design_source_hashes_version",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["models.id"],
            name=op.f("fk_design_source_hashes_model_id_models"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("sha256", name=op.f("pk_design_source_hashes")),
    )
    with op.batch_alter_table("design_source_hashes", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_design_source_hashes_design_version_id"),
            ["design_version_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_design_source_hashes_model_id"), ["model_id"], unique=False
        )

    op.create_table(
        "design_version_parents",
        sa.Column("model_id", sa.Integer(), nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("parent_version_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "parent_version_id < version_id",
            name=op.f("ck_design_version_parents_parent_is_earlier"),
        ),
        sa.CheckConstraint(
            "position >= 0",
            name=op.f("ck_design_version_parents_position_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["model_id", "parent_version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_design_version_parents_parent",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_id", "version_id"],
            ["design_versions.model_id", "design_versions.id"],
            name="fk_design_version_parents_version",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "version_id", "parent_version_id", name=op.f("pk_design_version_parents")
        ),
        sa.UniqueConstraint(
            "version_id", "position", name="uq_design_version_parents_position"
        ),
    )
    with op.batch_alter_table("design_version_parents", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_design_version_parents_model_id"), ["model_id"], unique=False
        )
        batch_op.create_index(
            "ix_design_version_parents_parent", ["parent_version_id"], unique=False
        )

    # Plain column additions first: no rebuild, and the backfill needs them.
    op.add_column(
        "models",
        sa.Column(
            "next_design_version_number",
            sa.Integer(),
            server_default="1",
            nullable=False,
        ),
    )
    op.add_column(
        "models", sa.Column("active_design_version_id", sa.Integer(), nullable=True)
    )
    op.add_column("files", sa.Column("design_version_id", sa.Integer(), nullable=True))
    op.add_column(
        "share_links", sa.Column("design_version_id", sa.Integer(), nullable=True)
    )

    op.execute(
        sa.text(
            """
            INSERT INTO design_versions
                (model_id, number, label, notes, origin, created_at, created_by,
                 archived_at)
            SELECT m.id, 1, NULL, NULL, 'migrated',
                   COALESCE(
                       (SELECT MIN(f.uploaded_at) FROM files f
                        WHERE f.model_id = m.id),
                       m.created_at
                   ),
                   m.created_by, NULL
            FROM models m
            WHERE EXISTS (SELECT 1 FROM files f WHERE f.model_id = m.id)
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE files SET design_version_id = (
                SELECT dv.id FROM design_versions dv
                WHERE dv.model_id = files.model_id AND dv.number = 1
            )
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE models SET
                active_design_version_id = (
                    SELECT dv.id FROM design_versions dv
                    WHERE dv.model_id = models.id AND dv.number = 1
                ),
                next_design_version_number = CASE
                    WHEN EXISTS (
                        SELECT 1 FROM design_versions dv
                        WHERE dv.model_id = models.id
                    ) THEN 2 ELSE 1 END
            """
        )
    )
    op.execute(
        sa.text(
            """
            INSERT INTO design_source_hashes
                (sha256, model_id, design_version_id, created_at)
            SELECT m.hash, m.id, m.active_design_version_id, m.created_at
            FROM models m
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE share_links SET design_version_id = (
                SELECT m.active_design_version_id FROM models m
                WHERE m.id = share_links.model_id
            )
            """
        )
    )

    bind = op.get_bind()
    # Plain index operations need no rebuild; the old partial index goes first
    # so the reflected rebuild never copies it.
    op.drop_index("uq_files_live_recommended_gcode_text", table_name="files")
    with _SQLiteRebuild(bind):
        with op.batch_alter_table("files", schema=None) as batch_op:
            batch_op.alter_column(
                "design_version_id", existing_type=sa.Integer(), nullable=False
            )
            batch_op.create_foreign_key(
                "fk_files_design_version",
                "design_versions",
                ["model_id", "design_version_id"],
                ["model_id", "id"],
            )
        with op.batch_alter_table("models", schema=None) as batch_op:
            batch_op.create_foreign_key(
                "fk_models_active_design_version",
                "design_versions",
                ["id", "active_design_version_id"],
                ["model_id", "id"],
                use_alter=True,
            )
        with op.batch_alter_table("share_links", schema=None) as batch_op:
            batch_op.create_foreign_key(
                batch_op.f("fk_share_links_design_version_id_design_versions"),
                "design_versions",
                ["design_version_id"],
                ["id"],
                ondelete="CASCADE",
            )
    op.create_index(
        "ix_files_version_deleted_type",
        "files",
        ["design_version_id", "deleted_at", "file_type"],
        unique=False,
    )
    op.create_index(
        "uq_files_live_recommended_gcode_version",
        "files",
        ["design_version_id"],
        unique=True,
        sqlite_where=sa.text(_RECOMMENDED_SQLITE),
        postgresql_where=sa.text(_RECOMMENDED_POSTGRESQL),
    )
    op.create_index(
        op.f("ix_models_active_design_version_id"),
        "models",
        ["active_design_version_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_share_links_design_version_id"),
        "share_links",
        ["design_version_id"],
        unique=False,
    )
    # An offline render has no rows to check; the backfill above is plain SQL.
    if not context.is_offline_mode():
        _verify(bind)


def downgrade() -> None:
    # Restore the per-Model invariant: keep the active version's recommended
    # Revision, otherwise the newest recommended one.
    op.execute(
        sa.text(
            """
            UPDATE files SET is_recommended = FALSE
            WHERE file_type = 'GCODE' AND is_recommended IS TRUE
              AND deleted_at IS NULL
              AND id <> (
                  SELECT keep.id FROM files keep
                  JOIN models m ON m.id = keep.model_id
                  WHERE keep.model_id = files.model_id
                    AND keep.file_type = 'GCODE'
                    AND keep.is_recommended IS TRUE
                    AND keep.deleted_at IS NULL
                  ORDER BY CASE WHEN keep.design_version_id
                                     = m.active_design_version_id
                                THEN 0 ELSE 1 END,
                           keep.version DESC, keep.id DESC
                  LIMIT 1
              )
            """
        )
    )
    bind = op.get_bind()
    op.drop_index(op.f("ix_share_links_design_version_id"), table_name="share_links")
    op.drop_index(op.f("ix_models_active_design_version_id"), table_name="models")
    op.drop_index("uq_files_live_recommended_gcode_version", table_name="files")
    op.drop_index("ix_files_version_deleted_type", table_name="files")
    with _SQLiteRebuild(bind):
        with op.batch_alter_table("share_links", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("fk_share_links_design_version_id_design_versions"),
                type_="foreignkey",
            )
            batch_op.drop_column("design_version_id")
        with op.batch_alter_table("models", schema=None) as batch_op:
            batch_op.drop_constraint(
                "fk_models_active_design_version", type_="foreignkey"
            )
            batch_op.drop_column("active_design_version_id")
            batch_op.drop_column("next_design_version_number")
        with op.batch_alter_table("files", schema=None) as batch_op:
            batch_op.drop_constraint("fk_files_design_version", type_="foreignkey")
            batch_op.drop_column("design_version_id")
    op.create_index(
        "uq_files_live_recommended_gcode_text",
        "files",
        ["model_id"],
        unique=True,
        sqlite_where=sa.text(_RECOMMENDED_SQLITE),
        postgresql_where=sa.text(_RECOMMENDED_POSTGRESQL),
    )

    with op.batch_alter_table("design_version_parents", schema=None) as batch_op:
        batch_op.drop_index("ix_design_version_parents_parent")
        batch_op.drop_index(batch_op.f("ix_design_version_parents_model_id"))
    op.drop_table("design_version_parents")
    with op.batch_alter_table("design_source_hashes", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_design_source_hashes_model_id"))
        batch_op.drop_index(batch_op.f("ix_design_source_hashes_design_version_id"))
    op.drop_table("design_source_hashes")
    op.drop_table("design_versions")
