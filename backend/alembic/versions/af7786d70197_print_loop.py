"""Store what the print loop needs: discovery, slicer jobs, start times, photos and requests.

New tables hold discovered printers, OctoPrint key requests, prints asked for by a
slicer, print requests, 3MF exports, print photos, what a person said about a print,
start options and failure alerts. ``print_jobs`` gains its start time and ``share_links`` can point
at a collection. Existing rows keep their meaning: jobs start as soon as possible,
links still open one model and notification channels keep sending text only.
``notification_channels.target`` was a native enum on PostgreSQL and an unchecked
``VARCHAR`` on SQLite, both holding member names. It becomes text holding the stored
value, limited to the known targets. ``refused`` records an answer that said no.
Printers photograph a print that ends when they have a camera.

A downgrade removes what the previous release cannot read: the new kinds of Job,
their cursors and notifications, and the links that open a collection. A print that
waits for its hour must not start at once, so it is held as ``feed_state_unknown``,
which the previous release holds as well. Chosen start options are forgotten, and the
printer decides them again. Channels the previous release cannot send
to go with their deliveries and insight subscriptions, and a refusal is recorded as
``transport``.

Revision ID: af7786d70197
Revises: 39a518949a92
Create Date: 2026-12-28 17:30:52.024600

"""

from contextlib import contextmanager
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from app.db import analytics_review_capture_v1

# revision identifiers, used by Alembic.
revision: str = "af7786d70197"
down_revision: Union[str, Sequence[str], None] = "39a518949a92"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Kept for downgrades: installations on PostgreSQL stored the target in this type.
_LEGACY_TARGET = sa.Enum(
    "WEBHOOK", "DISCORD", "TELEGRAM", "NTFY", name="notificationtarget"
)
_ADDED = "('bark', 'wecom', 'feishu', 'dingtalk')"


@contextmanager
def _preserve_sqlite_triggers():
    """Keep every trigger across the SQLite table rebuilds."""
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        yield
        return
    triggers = bind.execute(
        sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
    ).all()
    for name, _sql in triggers:
        quoted = name.replace('"', '""')
        bind.exec_driver_sql(f'DROP TRIGGER "{quoted}"')
    try:
        yield
    finally:
        for _name, sql in triggers:
            bind.exec_driver_sql(sql)


def upgrade() -> None:
    """Upgrade schema."""
    with _preserve_sqlite_triggers():
        op.create_table(
            "discovered_printers",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("provider", sa.Text(), nullable=False),
            sa.Column("method", sa.Text(), nullable=False),
            sa.Column("identity", sa.String(length=255), nullable=False),
            sa.Column("host", sa.String(length=15), nullable=False),
            sa.Column("port", sa.Integer(), nullable=False),
            sa.Column("address", sa.String(length=255), nullable=False),
            sa.Column("variant", sa.String(length=64), nullable=True),
            sa.Column("name", sa.String(length=120), nullable=True),
            sa.Column("model", sa.String(length=120), nullable=True),
            sa.Column("serial", sa.String(length=64), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.Column("missed_scans", sa.Integer(), nullable=False),
            sa.Column("dismissed_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "method IN ('bambu_announcements', 'mdns', 'elegoo_broadcast', 'network_probe')",
                name=op.f("ck_discovered_printers_method_values"),
            ),
            sa.CheckConstraint(
                "provider IN ('moonraker', 'bambu_lan', 'prusalink', 'elegoo_centauri', 'octoprint', 'flashforge', 'creality_lan', 'duet', 'ultimaker', 'raise3d')",
                name=op.f("ck_discovered_printers_provider_values"),
            ),
            sa.CheckConstraint(
                "last_seen_at >= first_seen_at",
                name=op.f("ck_discovered_printers_seen_in_order"),
            ),
            sa.CheckConstraint(
                "missed_scans >= 0",
                name=op.f("ck_discovered_printers_missed_scans_nonnegative"),
            ),
            sa.CheckConstraint(
                "port BETWEEN 1 AND 65535",
                name=op.f("ck_discovered_printers_port_range"),
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_discovered_printers")),
        )
        with op.batch_alter_table("discovered_printers", schema=None) as batch_op:
            batch_op.create_index(
                "uq_discovered_printers_provider_identity",
                ["provider", "identity"],
                unique=True,
            )

        op.create_table(
            "printer_discovery_detectors",
            sa.Column("method", sa.Text(), nullable=False),
            sa.Column("outcome", sa.Text(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(
                "(outcome = 'ran') = (reason IS NULL)",
                name=op.f("ck_printer_discovery_detectors_reason_required"),
            ),
            sa.CheckConstraint(
                "method IN ('bambu_announcements', 'mdns', 'elegoo_broadcast', 'network_probe')",
                name=op.f("ck_printer_discovery_detectors_method_values"),
            ),
            sa.CheckConstraint(
                "outcome IN ('ran', 'unavailable', 'failed')",
                name=op.f("ck_printer_discovery_detectors_outcome_values"),
            ),
            sa.CheckConstraint(
                "reason IN ('bridge_network', 'no_range', 'socket_unavailable')",
                name=op.f("ck_printer_discovery_detectors_reason_values"),
            ),
            sa.PrimaryKeyConstraint(
                "method", name=op.f("pk_printer_discovery_detectors")
            ),
        )
        op.create_table(
            "printer_discovery_ranges",
            sa.Column("cidr", sa.String(length=18), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("cidr", name=op.f("pk_printer_discovery_ranges")),
        )
        op.create_table(
            "printer_discovery_settings",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("background_enabled", sa.Boolean(), nullable=False),
            sa.Column("cadence", sa.Text(), nullable=False),
            sa.Column("probe_mode", sa.Text(), nullable=False),
            sa.CheckConstraint(
                "cadence IN ('hourly', 'six_hours', 'daily')",
                name=op.f("ck_printer_discovery_settings_cadence_values"),
            ),
            sa.CheckConstraint(
                "probe_mode IN ('off', 'on_demand', 'background')",
                name=op.f("ck_printer_discovery_settings_probe_mode_values"),
            ),
            sa.CheckConstraint(
                "id = 1", name=op.f("ck_printer_discovery_settings_singleton")
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_printer_discovery_settings")),
        )
        op.create_table(
            "automatic_promotions",
            sa.Column("file_id", sa.Integer(), nullable=False),
            sa.Column("previous_status", sa.Text(), nullable=True),
            sa.CheckConstraint(
                "previous_status IN ('known_good', 'needs_test', 'failed', 'archived')",
                name=op.f("ck_automatic_promotions_previous_status_values"),
            ),
            sa.ForeignKeyConstraint(
                ["file_id"],
                ["files.id"],
                name=op.f("fk_automatic_promotions_file_id_files"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("file_id", name=op.f("pk_automatic_promotions")),
        )
        op.create_table(
            "failure_detector",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("url", sa.String(length=512), nullable=False),
            sa.Column("access_token", sa.Text(), nullable=True),
            sa.Column("photo_base_url", sa.String(length=512), nullable=False),
            sa.Column("problem", sa.Text(), nullable=True),
            sa.Column("checked_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("updated_by", sa.Integer(), nullable=True),
            sa.CheckConstraint(
                "problem IN ('address_not_allowed', 'unreachable', 'timeout', 'unauthorized', 'photo_unreachable', 'unexpected_answer')",
                name=op.f("ck_failure_detector_problem_values"),
            ),
            sa.CheckConstraint("id = 1", name=op.f("ck_failure_detector_single_row")),
            sa.CheckConstraint(
                "problem IS NULL OR checked_at IS NOT NULL",
                name=op.f("ck_failure_detector_problem_was_checked"),
            ),
            sa.ForeignKeyConstraint(
                ["updated_by"],
                ["users.id"],
                name=op.f("fk_failure_detector_updated_by_users"),
                ondelete="SET NULL",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_failure_detector")),
        )
        op.create_table(
            "octoprint_key_requests",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), nullable=False),
            sa.Column("address", sa.String(length=512), nullable=False),
            sa.Column("app_token", sa.Text(), nullable=False),
            sa.Column("api_key", sa.Text(), nullable=True),
            sa.Column("answered_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["owner_user_id"],
                ["users.id"],
                name=op.f("fk_octoprint_key_requests_owner_user_id_users"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_octoprint_key_requests")),
        )
        with op.batch_alter_table("octoprint_key_requests", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_octoprint_key_requests_owner_user_id"),
                ["owner_user_id"],
                unique=False,
            )

        op.create_table(
            "printer_failure_settings",
            sa.Column("printer_id", sa.Integer(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("sensitivity", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("updated_by", sa.Integer(), nullable=True),
            sa.CheckConstraint(
                "sensitivity IN ('low', 'normal', 'high')",
                name=op.f("ck_printer_failure_settings_sensitivity_values"),
            ),
            sa.ForeignKeyConstraint(
                ["printer_id"],
                ["printers.id"],
                name=op.f("fk_printer_failure_settings_printer_id_printers"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["updated_by"],
                ["users.id"],
                name=op.f("fk_printer_failure_settings_updated_by_users"),
                ondelete="SET NULL",
            ),
            sa.PrimaryKeyConstraint(
                "printer_id", name=op.f("pk_printer_failure_settings")
            ),
        )
        op.create_table(
            "slicer_print_requests",
            sa.Column("upload_job_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("api_key_id", sa.Integer(), nullable=False),
            sa.Column("printer_id", sa.Integer(), nullable=False),
            sa.Column("ingestion_key", sa.String(length=64), nullable=False),
            sa.Column("plate_index", sa.Integer(), nullable=True),
            sa.Column("state", sa.Text(), nullable=False),
            sa.Column("refusal_code", sa.String(length=128), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("settled_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "(state = 'refused') = (refusal_code IS NOT NULL)",
                name=op.f("ck_slicer_print_requests_refusal_coded"),
            ),
            sa.CheckConstraint(
                "(state = 'waiting') = (settled_at IS NULL)",
                name=op.f("ck_slicer_print_requests_settled_dated"),
            ),
            sa.CheckConstraint(
                "state IN ('waiting', 'queued', 'refused')",
                name=op.f("ck_slicer_print_requests_state_values"),
            ),
            sa.CheckConstraint(
                "plate_index IS NULL OR plate_index > 0",
                name=op.f("ck_slicer_print_requests_positive_plate"),
            ),
            sa.ForeignKeyConstraint(
                ["api_key_id"],
                ["api_keys.id"],
                name=op.f("fk_slicer_print_requests_api_key_id_api_keys"),
            ),
            sa.ForeignKeyConstraint(
                ["printer_id"],
                ["printers.id"],
                name=op.f("fk_slicer_print_requests_printer_id_printers"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["upload_job_id"],
                ["jobs.id"],
                name=op.f("fk_slicer_print_requests_upload_job_id_jobs"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.id"],
                name=op.f("fk_slicer_print_requests_user_id_users"),
            ),
            sa.PrimaryKeyConstraint(
                "upload_job_id", name=op.f("pk_slicer_print_requests")
            ),
        )
        with op.batch_alter_table("slicer_print_requests", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_slicer_print_requests_api_key_id"),
                ["api_key_id"],
                unique=False,
            )
            batch_op.create_index(
                batch_op.f("ix_slicer_print_requests_printer_id"),
                ["printer_id"],
                unique=False,
            )
            batch_op.create_index(
                batch_op.f("ix_slicer_print_requests_user_id"),
                ["user_id"],
                unique=False,
            )
            batch_op.create_index(
                "ix_slicer_print_requests_waiting",
                ["created_at", "upload_job_id"],
                unique=False,
                sqlite_where=sa.text("state = 'waiting'"),
                postgresql_where=sa.text("state = 'waiting'"),
            )

        op.create_table(
            "multipart_exports",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), nullable=False),
            sa.Column("multipart_model_id", sa.Integer(), nullable=False),
            sa.Column("job_id", sa.String(), nullable=True),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("request_json", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["job_id"],
                ["jobs.id"],
                name=op.f("fk_multipart_exports_job_id_jobs"),
                ondelete="SET NULL",
            ),
            sa.ForeignKeyConstraint(
                ["multipart_model_id"],
                ["multipart_models.id"],
                name=op.f("fk_multipart_exports_multipart_model_id_multipart_models"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["owner_user_id"],
                ["users.id"],
                name=op.f("fk_multipart_exports_owner_user_id_users"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_multipart_exports")),
        )
        with op.batch_alter_table("multipart_exports", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_multipart_exports_expires_at"),
                ["expires_at"],
                unique=False,
            )
            batch_op.create_index(
                batch_op.f("ix_multipart_exports_job_id"), ["job_id"], unique=False
            )
            batch_op.create_index(
                batch_op.f("ix_multipart_exports_multipart_model_id"),
                ["multipart_model_id"],
                unique=False,
            )
            batch_op.create_index(
                "ix_multipart_exports_owner_created",
                ["owner_user_id", "created_at"],
                unique=False,
            )

        op.create_table(
            "print_failure_watches",
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("printer_id", sa.Integer(), nullable=False),
            sa.Column("due_at", sa.DateTime(), nullable=False),
            sa.Column("observed_at", sa.DateTime(), nullable=True),
            sa.Column("watched_s", sa.Float(), nullable=False),
            sa.Column("recent", sa.Float(), nullable=False),
            sa.Column("baseline", sa.Float(), nullable=False),
            sa.Column("dismissals", sa.Integer(), nullable=False),
            sa.Column("problem", sa.Text(), nullable=True),
            sa.Column("failures", sa.Integer(), nullable=False),
            sa.CheckConstraint(
                "problem IN ('no_camera', 'camera_unavailable', 'detector_unavailable')",
                name=op.f("ck_print_failure_watches_problem_values"),
            ),
            sa.CheckConstraint(
                "(problem IS NULL) = (failures = 0)",
                name=op.f("ck_print_failure_watches_problem_counted"),
            ),
            sa.CheckConstraint(
                "dismissals >= 0 AND failures >= 0",
                name=op.f("ck_print_failure_watches_counts"),
            ),
            sa.CheckConstraint(
                "watched_s >= 0 AND recent BETWEEN 0 AND 1 AND baseline BETWEEN 0 AND 1",
                name=op.f("ck_print_failure_watches_evidence_range"),
            ),
            sa.ForeignKeyConstraint(
                ["job_id"],
                ["print_jobs.id"],
                name=op.f("fk_print_failure_watches_job_id_print_jobs"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["printer_id"],
                ["printers.id"],
                name=op.f("fk_print_failure_watches_printer_id_printers"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("job_id", name=op.f("pk_print_failure_watches")),
        )
        with op.batch_alter_table("print_failure_watches", schema=None) as batch_op:
            batch_op.create_index(
                "ix_print_failure_watches_due", ["due_at", "job_id"], unique=False
            )
            batch_op.create_index(
                batch_op.f("ix_print_failure_watches_printer_id"),
                ["printer_id"],
                unique=False,
            )

        op.create_table(
            "print_photo_requests",
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["job_id"],
                ["print_jobs.id"],
                name=op.f("fk_print_photo_requests_job_id_print_jobs"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("job_id", name=op.f("pk_print_photo_requests")),
        )
        with op.batch_alter_table("print_photo_requests", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_print_photo_requests_finished_at"),
                ["finished_at"],
                unique=False,
            )

        op.create_table(
            "print_photos",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("kind", sa.Text(), nullable=False),
            sa.Column("captured_at", sa.DateTime(), nullable=False),
            sa.Column("filename", sa.String(length=64), nullable=False),
            sa.Column("content_type", sa.Text(), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False),
            sa.Column("sha256", sa.String(length=64), nullable=False),
            sa.Column("width", sa.Integer(), nullable=False),
            sa.Column("height", sa.Integer(), nullable=False),
            sa.CheckConstraint(
                "content_type IN ('image/jpeg', 'image/png')",
                name=op.f("ck_print_photos_content_type_values"),
            ),
            sa.CheckConstraint(
                "kind IN ('finish', 'alert')", name=op.f("ck_print_photos_kind_values")
            ),
            sa.CheckConstraint(
                "size_bytes > 0 AND width > 0 AND height > 0",
                name=op.f("ck_print_photos_photo_size_positive"),
            ),
            sa.ForeignKeyConstraint(
                ["job_id"],
                ["print_jobs.id"],
                name=op.f("fk_print_photos_job_id_print_jobs"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_print_photos")),
        )
        with op.batch_alter_table("print_photos", schema=None) as batch_op:
            batch_op.create_index(
                "ix_print_photos_job_captured",
                ["job_id", "captured_at", "id"],
                unique=False,
            )
            batch_op.create_index(
                "uq_print_photos_finish",
                ["job_id"],
                unique=True,
                sqlite_where=sa.text("kind = 'finish'"),
                postgresql_where=sa.text("kind = 'finish'"),
            )

        op.create_table(
            "print_requests",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("share_link_id", sa.Integer(), nullable=False),
            sa.Column("model_id", sa.Integer(), nullable=True),
            sa.Column("model_name", sa.String(length=255), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("requester_name", sa.String(length=80), nullable=False),
            sa.Column("contact", sa.String(length=200), nullable=True),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("material_wish", sa.String(length=200), nullable=True),
            sa.Column("message", sa.String(length=1000), nullable=True),
            sa.Column("state", sa.Text(), nullable=False),
            sa.Column("decline_message", sa.String(length=500), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("accepted_at", sa.DateTime(), nullable=True),
            sa.Column("closed_at", sa.DateTime(), nullable=True),
            sa.CheckConstraint(
                "(state IN ('ready', 'declined')) = (closed_at IS NOT NULL)",
                name=op.f("ck_print_requests_closed_has_date"),
            ),
            sa.CheckConstraint(
                "decline_message IS NULL OR state = 'declined'",
                name=op.f("ck_print_requests_decline_message_state"),
            ),
            sa.CheckConstraint(
                "state IN ('received', 'accepted', 'ready', 'declined')",
                name=op.f("ck_print_requests_state_values"),
            ),
            sa.CheckConstraint(
                "quantity BETWEEN 1 AND 100",
                name=op.f("ck_print_requests_quantity_range"),
            ),
            sa.ForeignKeyConstraint(
                ["model_id"],
                ["models.id"],
                name=op.f("fk_print_requests_model_id_models"),
                ondelete="SET NULL",
            ),
            sa.ForeignKeyConstraint(
                ["share_link_id"],
                ["share_links.id"],
                name=op.f("fk_print_requests_share_link_id_share_links"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_print_requests")),
        )
        with op.batch_alter_table("print_requests", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_print_requests_closed_at"), ["closed_at"], unique=False
            )
            batch_op.create_index(
                "ix_print_requests_link_state", ["share_link_id", "state"], unique=False
            )
            batch_op.create_index(
                batch_op.f("ix_print_requests_model_id"), ["model_id"], unique=False
            )
            batch_op.create_index(
                "ix_print_requests_state_id", ["state", "id"], unique=False
            )
            batch_op.create_index(
                batch_op.f("ix_print_requests_token_hash"), ["token_hash"], unique=True
            )

        op.create_table(
            "print_reviews",
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("verdict", sa.Text(), nullable=False),
            sa.Column("failure_category", sa.Text(), nullable=True),
            sa.Column("reviewed_by", sa.Integer(), nullable=True),
            sa.Column("reviewed_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(
                "failure_category IN ('adhesion', 'spaghetti', 'clog', 'layer_shift', 'filament_runout', 'power_loss', 'firmware_error', 'user_cancelled', 'unknown')",
                name=op.f("ck_print_reviews_failure_category_values"),
            ),
            sa.CheckConstraint(
                "verdict = 'bad' OR failure_category IS NULL",
                name=op.f("ck_print_reviews_review_reason_bad"),
            ),
            sa.CheckConstraint(
                "verdict IN ('good', 'bad')",
                name=op.f("ck_print_reviews_verdict_values"),
            ),
            sa.ForeignKeyConstraint(
                ["job_id"],
                ["print_jobs.id"],
                name=op.f("fk_print_reviews_job_id_print_jobs"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["reviewed_by"],
                ["users.id"],
                name=op.f("fk_print_reviews_reviewed_by_users"),
                ondelete="SET NULL",
            ),
            sa.PrimaryKeyConstraint("job_id", name=op.f("pk_print_reviews")),
        )
        with op.batch_alter_table("print_reviews", schema=None) as batch_op:
            batch_op.create_index(
                "ix_print_reviews_bad",
                ["job_id"],
                unique=False,
                sqlite_where=sa.text("verdict = 'bad'"),
                postgresql_where=sa.text("verdict = 'bad'"),
            )

        op.create_table(
            "print_failure_alerts",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("printer_id", sa.Integer(), nullable=False),
            sa.Column("photo_id", sa.Integer(), nullable=True),
            sa.Column("raised_at", sa.DateTime(), nullable=False),
            sa.Column("state", sa.Text(), nullable=False),
            sa.Column("closed_at", sa.DateTime(), nullable=True),
            sa.Column("dismissed_by", sa.Integer(), nullable=True),
            sa.CheckConstraint(
                "(state = 'open') = (closed_at IS NULL)",
                name=op.f("ck_print_failure_alerts_closed_once"),
            ),
            sa.CheckConstraint(
                "state = 'dismissed' OR dismissed_by IS NULL",
                name=op.f("ck_print_failure_alerts_dismissed_by_person"),
            ),
            sa.CheckConstraint(
                "state IN ('open', 'dismissed', 'ended')",
                name=op.f("ck_print_failure_alerts_state_values"),
            ),
            sa.ForeignKeyConstraint(
                ["dismissed_by"],
                ["users.id"],
                name=op.f("fk_print_failure_alerts_dismissed_by_users"),
                ondelete="SET NULL",
            ),
            sa.ForeignKeyConstraint(
                ["job_id"],
                ["print_jobs.id"],
                name=op.f("fk_print_failure_alerts_job_id_print_jobs"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["photo_id"],
                ["print_photos.id"],
                name=op.f("fk_print_failure_alerts_photo_id_print_photos"),
                ondelete="SET NULL",
            ),
            sa.ForeignKeyConstraint(
                ["printer_id"],
                ["printers.id"],
                name=op.f("fk_print_failure_alerts_printer_id_printers"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_print_failure_alerts")),
        )
        with op.batch_alter_table("print_failure_alerts", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_print_failure_alerts_job_id"), ["job_id"], unique=False
            )
            batch_op.create_index(
                batch_op.f("ix_print_failure_alerts_photo_id"),
                ["photo_id"],
                unique=False,
            )
            batch_op.create_index(
                batch_op.f("ix_print_failure_alerts_printer_id"),
                ["printer_id"],
                unique=False,
            )
            batch_op.create_index(
                "uq_print_failure_alerts_open",
                ["job_id"],
                unique=True,
                sqlite_where=sa.text("state = 'open'"),
                postgresql_where=sa.text("state = 'open'"),
            )

        op.create_table(
            "print_job_start_options",
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("option", sa.Text(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.CheckConstraint(
                "option IN ('bed_levelling', 'flow_calibration', 'timelapse', 'first_layer_inspection')",
                name=op.f("ck_print_job_start_options_option_values"),
            ),
            sa.ForeignKeyConstraint(
                ["job_id"],
                ["print_jobs.id"],
                name=op.f("fk_print_job_start_options_job_id_print_jobs"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint(
                "job_id", "option", name=op.f("pk_print_job_start_options")
            ),
        )
        op.create_table(
            "print_request_jobs",
            sa.Column("print_job_id", sa.Integer(), nullable=False),
            sa.Column("request_id", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(
                ["print_job_id"],
                ["print_jobs.id"],
                name=op.f("fk_print_request_jobs_print_job_id_print_jobs"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["request_id"],
                ["print_requests.id"],
                name=op.f("fk_print_request_jobs_request_id_print_requests"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("print_job_id", name=op.f("pk_print_request_jobs")),
        )
        with op.batch_alter_table("print_request_jobs", schema=None) as batch_op:
            batch_op.create_index(
                batch_op.f("ix_print_request_jobs_request_id"),
                ["request_id"],
                unique=False,
            )

        with op.batch_alter_table(
            "derivative_group_regenerations", schema=None
        ) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_derivative_group_regenerations_definition_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_derivative_group_regenerations_definition_values"),
                "definition IN ('administration.audit', 'analytics.project', 'analytics.telemetry', 'analytics.telemetry_summary', 'analytics.insights', 'backups.automatic', 'backups.create', 'backups.retry_destination', 'backups.trash_gc', 'derivatives.canonical_3mf', 'derivatives.gcode', 'derivatives.mesh', 'derivatives.previews', 'derivatives.project_conversion', 'derivatives.plates', 'derivatives.project_profile', 'derivatives.toolpath', 'derivatives.viewer_mesh', 'derivatives.viewer_stl', 'identity.retention', 'inference.model_download', 'ingestion.archive_inspect', 'ingestion.archive_selection', 'ingestion.artifact_upload', 'ingestion.collection', 'ingestion.inbox_import', 'ingestion.inbox_resolve', 'ingestion.inbox_retention', 'ingestion.library_import', 'ingestion.upload', 'ingestion.upload_recovery', 'ingestion.url', 'ingestion.url_selection', 'ingestion.samples', 'ingestion.scratch_cleanup', 'library.export_cleanup', 'library.multipart_export', 'notifications.deliver', 'notifications.retention', 'printing.dispatch', 'printing.history_sync', 'printing.failure_watch', 'printing.energy_retention', 'printing.energy', 'printing.settle', 'printing.slicer_queue', 'printing.backfill', 'printing.discover', 'printing.finish_photo', 'search.caption', 'search.caption_queue', 'search.expand', 'search.generation', 'search.index', 'search.project', 'search.repair', 'sharing.request_retention', 'similarity.analyze', 'similarity.verify', 'sources.scan', 'storage.inventory', 'storage.migrate', 'work.housekeeping')",
            )

        with op.batch_alter_table("jobs", schema=None) as batch_op:
            batch_op.drop_constraint(batch_op.f("ck_jobs_kind_values"), type_="check")
            batch_op.create_check_constraint(
                batch_op.f("ck_jobs_kind_values"),
                "kind IN ('administration.audit', 'analytics.project', 'analytics.telemetry', 'analytics.telemetry_summary', 'analytics.insights', 'backups.automatic', 'backups.create', 'backups.retry_destination', 'backups.trash_gc', 'derivatives.canonical_3mf', 'derivatives.gcode', 'derivatives.mesh', 'derivatives.previews', 'derivatives.project_conversion', 'derivatives.plates', 'derivatives.project_profile', 'derivatives.toolpath', 'derivatives.viewer_mesh', 'derivatives.viewer_stl', 'identity.retention', 'inference.model_download', 'ingestion.archive_inspect', 'ingestion.archive_selection', 'ingestion.artifact_upload', 'ingestion.collection', 'ingestion.inbox_import', 'ingestion.inbox_resolve', 'ingestion.inbox_retention', 'ingestion.library_import', 'ingestion.upload', 'ingestion.upload_recovery', 'ingestion.url', 'ingestion.url_selection', 'ingestion.samples', 'ingestion.scratch_cleanup', 'library.export_cleanup', 'library.multipart_export', 'notifications.deliver', 'notifications.retention', 'printing.dispatch', 'printing.history_sync', 'printing.failure_watch', 'printing.energy_retention', 'printing.energy', 'printing.settle', 'printing.slicer_queue', 'printing.backfill', 'printing.discover', 'printing.finish_photo', 'search.caption', 'search.caption_queue', 'search.expand', 'search.generation', 'search.index', 'search.project', 'search.repair', 'sharing.request_retention', 'similarity.analyze', 'similarity.verify', 'sources.scan', 'storage.inventory', 'storage.migrate', 'work.housekeeping')",
            )

        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.alter_column(
                "target",
                existing_type=sa.VARCHAR(length=8),
                type_=sa.Text(),
                existing_nullable=False,
                postgresql_using="target::text",
            )
        op.execute("UPDATE notification_channels SET target = lower(target)")
        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_channels_last_failure_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_channels_last_failure_values"),
                "last_failure IN ('render_failed', 'blocked_host', 'http', 'refused', 'timeout', 'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_channels_target_values"),
                "target IN ('webhook', 'discord', 'telegram', 'ntfy', 'bark', 'wecom', 'feishu', 'dingtalk')",
            )

        with op.batch_alter_table("notification_deliveries", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_deliveries_last_failure_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_deliveries_last_failure_values"),
                "last_failure IN ('render_failed', 'blocked_host', 'http', 'refused', 'timeout', 'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')",
            )

        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    "include_photo", sa.Boolean(), server_default="0", nullable=False
                )
            )

        with op.batch_alter_table("notification_deliveries", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_deliveries_event_type_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_deliveries_event_type_values"),
                "event_type IN ('print_completed', 'print_failed', 'print_cancelled', 'print_failure_suspected', 'printer_offline', 'storage_regression', 'storage_recovery', 'storage_audit_failed', 'storage_audit_cancelled', 'storage_audit_overdue', 'storage_repair_failed', 'analytics_insight', 'vault_migration', 'print_request_received')",
            )

        with op.batch_alter_table("print_jobs", schema=None) as batch_op:
            batch_op.add_column(sa.Column("start_mode", sa.Text(), nullable=True))
            batch_op.add_column(
                sa.Column("scheduled_start_at", sa.DateTime(), nullable=True)
            )
            batch_op.add_column(
                sa.Column("latest_start_at", sa.DateTime(), nullable=True)
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_cheapest_has_latest_start"),
                "(start_mode IS NOT NULL AND start_mode = 'cheapest') = (latest_start_at IS NOT NULL)",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                "hold_reason_before_restore IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported', 'start_window_missed')",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"), type_="check"
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"),
                "hold_reason IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported', 'restored_from_backup', 'start_window_missed')",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_start_before_latest"),
                "latest_start_at IS NULL OR latest_start_at >= scheduled_start_at",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_start_mode_has_time"),
                "(start_mode IS NULL) = (scheduled_start_at IS NULL)",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_start_mode_values"),
                "start_mode IN ('at_time', 'cheapest')",
            )
            batch_op.create_index(
                "ix_print_jobs_scheduled_start",
                ["scheduled_start_at"],
                unique=False,
                sqlite_where=sa.text(
                    "state = 'QUEUED' AND scheduled_start_at IS NOT NULL"
                ),
                postgresql_where=sa.text(
                    "state = 'QUEUED' AND scheduled_start_at IS NOT NULL"
                ),
            )

        with op.batch_alter_table("printers", schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    "photo_on_finish", sa.Boolean(), server_default="1", nullable=False
                )
            )

        with op.batch_alter_table("reconcile_cursors", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_reconcile_cursors_source_values"), type_="check"
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_reconcile_cursors_source_values"),
                "source IN ('administration.audit', 'analytics.project', 'analytics.telemetry', 'analytics.telemetry_summary', 'analytics.insights', 'backups.automatic', 'backups.create', 'backups.retry_destination', 'backups.trash_gc', 'derivatives.canonical_3mf', 'derivatives.gcode', 'derivatives.mesh', 'derivatives.previews', 'derivatives.project_conversion', 'derivatives.plates', 'derivatives.project_profile', 'derivatives.toolpath', 'derivatives.viewer_mesh', 'derivatives.viewer_stl', 'identity.retention', 'inference.model_download', 'ingestion.archive_inspect', 'ingestion.archive_selection', 'ingestion.artifact_upload', 'ingestion.collection', 'ingestion.inbox_import', 'ingestion.inbox_resolve', 'ingestion.inbox_retention', 'ingestion.library_import', 'ingestion.upload', 'ingestion.upload_recovery', 'ingestion.url', 'ingestion.url_selection', 'ingestion.samples', 'ingestion.scratch_cleanup', 'library.export_cleanup', 'library.multipart_export', 'notifications.deliver', 'notifications.retention', 'printing.dispatch', 'printing.history_sync', 'printing.failure_watch', 'printing.energy_retention', 'printing.energy', 'printing.settle', 'printing.slicer_queue', 'printing.backfill', 'printing.discover', 'printing.finish_photo', 'search.caption', 'search.caption_queue', 'search.expand', 'search.generation', 'search.index', 'search.project', 'search.repair', 'sharing.request_retention', 'similarity.analyze', 'similarity.verify', 'sources.scan', 'storage.inventory', 'storage.migrate', 'work.housekeeping')",
            )

        with op.batch_alter_table("share_links", schema=None) as batch_op:
            batch_op.add_column(sa.Column("collection_id", sa.Integer(), nullable=True))
            batch_op.add_column(
                sa.Column(
                    "include_descendants",
                    sa.Boolean(),
                    server_default=sa.text("(false)"),
                    nullable=False,
                )
            )
            batch_op.add_column(
                sa.Column(
                    "allow_requests",
                    sa.Boolean(),
                    server_default=sa.text("(false)"),
                    nullable=False,
                )
            )
            batch_op.alter_column("model_id", existing_type=sa.INTEGER(), nullable=True)
            batch_op.create_check_constraint(
                batch_op.f("ck_share_links_collection_options"),
                "collection_id IS NOT NULL OR NOT (include_descendants OR allow_requests)",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_share_links_model_options"),
                "model_id IS NOT NULL OR (design_version_id IS NULL AND selected_file_ids_json IS NULL)",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_share_links_one_target"),
                "(model_id IS NULL) <> (collection_id IS NULL)",
            )
            batch_op.create_index(
                batch_op.f("ix_share_links_collection_id"),
                ["collection_id"],
                unique=False,
            )
            batch_op.create_index(
                "ix_share_links_requests_owner",
                ["allow_requests", "created_by"],
                unique=False,
            )
            batch_op.create_foreign_key(
                batch_op.f("fk_share_links_collection_id_collections"),
                "collections",
                ["collection_id"],
                ["id"],
                ondelete="CASCADE",
            )
    analytics_review_capture_v1.install(op.get_bind())


def downgrade() -> None:
    """Downgrade schema."""
    analytics_review_capture_v1.uninstall(op.get_bind())
    op.execute(
        "UPDATE print_jobs SET hold_reason = 'feed_state_unknown' "
        "WHERE hold_reason = 'start_window_missed' "
        "OR (state = 'QUEUED' AND start_mode IS NOT NULL AND hold_reason IS NULL)"
    )
    op.execute(
        "UPDATE print_jobs SET hold_reason_before_restore = 'feed_state_unknown' "
        "WHERE hold_reason_before_restore = 'start_window_missed'"
    )
    op.execute("DELETE FROM share_links WHERE collection_id IS NOT NULL")
    op.execute(
        "DELETE FROM reconcile_cursors "
        "WHERE source IN ('library.export_cleanup', 'library.multipart_export', 'printing.failure_watch', 'printing.slicer_queue', 'printing.discover', 'printing.finish_photo', 'sharing.request_retention')"
    )
    op.execute(
        "DELETE FROM notification_deliveries "
        "WHERE event_type IN ('print_failure_suspected', 'print_request_received')"
    )
    op.execute(
        "DELETE FROM jobs "
        "WHERE kind IN ('library.export_cleanup', 'library.multipart_export', 'printing.failure_watch', 'printing.slicer_queue', 'printing.discover', 'printing.finish_photo', 'sharing.request_retention')"
    )
    op.execute(
        "DELETE FROM derivative_group_regenerations "
        "WHERE definition IN ('library.export_cleanup', 'library.multipart_export', 'printing.failure_watch', 'printing.slicer_queue', 'printing.discover', 'printing.finish_photo', 'sharing.request_retention')"
    )
    for table in ("insight_subscriptions", "notification_deliveries"):
        op.execute(
            f"DELETE FROM {table} WHERE channel_id IN "
            f"(SELECT id FROM notification_channels WHERE target IN {_ADDED})"
        )
    op.execute(f"DELETE FROM notification_channels WHERE target IN {_ADDED}")
    for table in ("notification_channels", "notification_deliveries"):
        op.execute(
            f"UPDATE {table} SET last_failure = 'transport' "
            "WHERE last_failure = 'refused'"
        )
    with _preserve_sqlite_triggers():
        with op.batch_alter_table("share_links", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("fk_share_links_collection_id_collections"),
                type_="foreignkey",
            )
            batch_op.drop_index("ix_share_links_requests_owner")
            batch_op.drop_index(batch_op.f("ix_share_links_collection_id"))
            batch_op.drop_constraint(
                batch_op.f("ck_share_links_one_target"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_share_links_model_options"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_share_links_collection_options"), type_="check"
            )
            batch_op.alter_column(
                "model_id", existing_type=sa.INTEGER(), nullable=False
            )
            batch_op.drop_column("allow_requests")
            batch_op.drop_column("include_descendants")
            batch_op.drop_column("collection_id")

        with op.batch_alter_table("reconcile_cursors", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_reconcile_cursors_source_values"), type_="check"
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_reconcile_cursors_source_values"),
                "source IN ('administration.audit', 'analytics.project', 'analytics.telemetry', 'analytics.telemetry_summary', 'analytics.insights', 'backups.automatic', 'backups.create', 'backups.retry_destination', 'backups.trash_gc', 'derivatives.canonical_3mf', 'derivatives.gcode', 'derivatives.mesh', 'derivatives.previews', 'derivatives.project_conversion', 'derivatives.plates', 'derivatives.project_profile', 'derivatives.toolpath', 'derivatives.viewer_mesh', 'derivatives.viewer_stl', 'identity.retention', 'inference.model_download', 'ingestion.archive_inspect', 'ingestion.archive_selection', 'ingestion.artifact_upload', 'ingestion.collection', 'ingestion.inbox_import', 'ingestion.inbox_resolve', 'ingestion.inbox_retention', 'ingestion.library_import', 'ingestion.upload', 'ingestion.upload_recovery', 'ingestion.url', 'ingestion.url_selection', 'ingestion.samples', 'ingestion.scratch_cleanup', 'notifications.deliver', 'notifications.retention', 'printing.dispatch', 'printing.history_sync', 'printing.energy_retention', 'printing.energy', 'printing.settle', 'printing.backfill', 'search.caption', 'search.caption_queue', 'search.expand', 'search.generation', 'search.index', 'search.project', 'search.repair', 'similarity.analyze', 'similarity.verify', 'sources.scan', 'storage.inventory', 'storage.migrate', 'work.housekeeping')",
            )

        with op.batch_alter_table("printers", schema=None) as batch_op:
            batch_op.drop_column("photo_on_finish")

        with op.batch_alter_table("print_jobs", schema=None) as batch_op:
            batch_op.drop_index(
                "ix_print_jobs_scheduled_start",
                sqlite_where=sa.text(
                    "state = 'QUEUED' AND scheduled_start_at IS NOT NULL"
                ),
                postgresql_where=sa.text(
                    "state = 'QUEUED' AND scheduled_start_at IS NOT NULL"
                ),
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_start_mode_values"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_start_mode_has_time"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_start_before_latest"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"), type_="check"
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_values"),
                "hold_reason IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported', 'restored_from_backup')",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_print_jobs_hold_reason_before_restore_values"),
                "hold_reason_before_restore IN ('feed_assignment_required', 'feed_slot_empty', 'feed_material_changed', 'feed_color_changed', 'feed_unit_missing', 'feed_state_unknown', 'feed_mapping_unsupported')",
            )
            batch_op.drop_constraint(
                batch_op.f("ck_print_jobs_cheapest_has_latest_start"), type_="check"
            )
            batch_op.drop_column("latest_start_at")
            batch_op.drop_column("scheduled_start_at")
            batch_op.drop_column("start_mode")

        with op.batch_alter_table("notification_deliveries", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_deliveries_event_type_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_deliveries_event_type_values"),
                "event_type IN ('print_completed', 'print_failed', 'print_cancelled', 'printer_offline', 'storage_regression', 'storage_recovery', 'storage_audit_failed', 'storage_audit_cancelled', 'storage_audit_overdue', 'storage_repair_failed', 'analytics_insight', 'vault_migration')",
            )

        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.drop_column("include_photo")

        with op.batch_alter_table("notification_deliveries", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_deliveries_last_failure_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_deliveries_last_failure_values"),
                "last_failure IN ('render_failed', 'blocked_host', 'http', 'timeout', 'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')",
            )

        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_notification_channels_target_values"), type_="check"
            )
            batch_op.drop_constraint(
                batch_op.f("ck_notification_channels_last_failure_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_notification_channels_last_failure_values"),
                "last_failure IN ('render_failed', 'blocked_host', 'http', 'timeout', 'unreachable', 'transport', 'cancelled', 'insight_subscription_withdrawn')",
            )
        op.execute("UPDATE notification_channels SET target = upper(target)")
        _LEGACY_TARGET.create(op.get_bind(), checkfirst=True)
        with op.batch_alter_table("notification_channels", schema=None) as batch_op:
            batch_op.alter_column(
                "target",
                existing_type=sa.Text(),
                type_=_LEGACY_TARGET,
                existing_nullable=False,
                postgresql_using="target::notificationtarget",
            )

        with op.batch_alter_table("jobs", schema=None) as batch_op:
            batch_op.drop_constraint(batch_op.f("ck_jobs_kind_values"), type_="check")
            batch_op.create_check_constraint(
                batch_op.f("ck_jobs_kind_values"),
                "kind IN ('administration.audit', 'analytics.project', 'analytics.telemetry', 'analytics.telemetry_summary', 'analytics.insights', 'backups.automatic', 'backups.create', 'backups.retry_destination', 'backups.trash_gc', 'derivatives.canonical_3mf', 'derivatives.gcode', 'derivatives.mesh', 'derivatives.previews', 'derivatives.project_conversion', 'derivatives.plates', 'derivatives.project_profile', 'derivatives.toolpath', 'derivatives.viewer_mesh', 'derivatives.viewer_stl', 'identity.retention', 'inference.model_download', 'ingestion.archive_inspect', 'ingestion.archive_selection', 'ingestion.artifact_upload', 'ingestion.collection', 'ingestion.inbox_import', 'ingestion.inbox_resolve', 'ingestion.inbox_retention', 'ingestion.library_import', 'ingestion.upload', 'ingestion.upload_recovery', 'ingestion.url', 'ingestion.url_selection', 'ingestion.samples', 'ingestion.scratch_cleanup', 'notifications.deliver', 'notifications.retention', 'printing.dispatch', 'printing.history_sync', 'printing.energy_retention', 'printing.energy', 'printing.settle', 'printing.backfill', 'search.caption', 'search.caption_queue', 'search.expand', 'search.generation', 'search.index', 'search.project', 'search.repair', 'similarity.analyze', 'similarity.verify', 'sources.scan', 'storage.inventory', 'storage.migrate', 'work.housekeeping')",
            )

        with op.batch_alter_table(
            "derivative_group_regenerations", schema=None
        ) as batch_op:
            batch_op.drop_constraint(
                batch_op.f("ck_derivative_group_regenerations_definition_values"),
                type_="check",
            )
            batch_op.create_check_constraint(
                batch_op.f("ck_derivative_group_regenerations_definition_values"),
                "definition IN ('administration.audit', 'analytics.project', 'analytics.telemetry', 'analytics.telemetry_summary', 'analytics.insights', 'backups.automatic', 'backups.create', 'backups.retry_destination', 'backups.trash_gc', 'derivatives.canonical_3mf', 'derivatives.gcode', 'derivatives.mesh', 'derivatives.previews', 'derivatives.project_conversion', 'derivatives.plates', 'derivatives.project_profile', 'derivatives.toolpath', 'derivatives.viewer_mesh', 'derivatives.viewer_stl', 'identity.retention', 'inference.model_download', 'ingestion.archive_inspect', 'ingestion.archive_selection', 'ingestion.artifact_upload', 'ingestion.collection', 'ingestion.inbox_import', 'ingestion.inbox_resolve', 'ingestion.inbox_retention', 'ingestion.library_import', 'ingestion.upload', 'ingestion.upload_recovery', 'ingestion.url', 'ingestion.url_selection', 'ingestion.samples', 'ingestion.scratch_cleanup', 'notifications.deliver', 'notifications.retention', 'printing.dispatch', 'printing.history_sync', 'printing.energy_retention', 'printing.energy', 'printing.settle', 'printing.backfill', 'search.caption', 'search.caption_queue', 'search.expand', 'search.generation', 'search.index', 'search.project', 'search.repair', 'similarity.analyze', 'similarity.verify', 'sources.scan', 'storage.inventory', 'storage.migrate', 'work.housekeeping')",
            )

        with op.batch_alter_table("print_request_jobs", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_print_request_jobs_request_id"))

        op.drop_table("print_request_jobs")
        op.drop_table("print_job_start_options")
        with op.batch_alter_table("print_failure_alerts", schema=None) as batch_op:
            batch_op.drop_index(
                "uq_print_failure_alerts_open",
                sqlite_where=sa.text("state = 'open'"),
                postgresql_where=sa.text("state = 'open'"),
            )
            batch_op.drop_index(batch_op.f("ix_print_failure_alerts_printer_id"))
            batch_op.drop_index(batch_op.f("ix_print_failure_alerts_photo_id"))
            batch_op.drop_index(batch_op.f("ix_print_failure_alerts_job_id"))

        op.drop_table("print_failure_alerts")
        with op.batch_alter_table("print_reviews", schema=None) as batch_op:
            batch_op.drop_index(
                "ix_print_reviews_bad",
                sqlite_where=sa.text("verdict = 'bad'"),
                postgresql_where=sa.text("verdict = 'bad'"),
            )

        op.drop_table("print_reviews")
        with op.batch_alter_table("print_requests", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_print_requests_token_hash"))
            batch_op.drop_index("ix_print_requests_state_id")
            batch_op.drop_index(batch_op.f("ix_print_requests_model_id"))
            batch_op.drop_index("ix_print_requests_link_state")
            batch_op.drop_index(batch_op.f("ix_print_requests_closed_at"))

        op.drop_table("print_requests")
        with op.batch_alter_table("print_photos", schema=None) as batch_op:
            batch_op.drop_index(
                "uq_print_photos_finish",
                sqlite_where=sa.text("kind = 'finish'"),
                postgresql_where=sa.text("kind = 'finish'"),
            )
            batch_op.drop_index("ix_print_photos_job_captured")

        op.drop_table("print_photos")
        with op.batch_alter_table("print_photo_requests", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_print_photo_requests_finished_at"))

        op.drop_table("print_photo_requests")
        with op.batch_alter_table("print_failure_watches", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_print_failure_watches_printer_id"))
            batch_op.drop_index("ix_print_failure_watches_due")

        op.drop_table("print_failure_watches")
        with op.batch_alter_table("multipart_exports", schema=None) as batch_op:
            batch_op.drop_index("ix_multipart_exports_owner_created")
            batch_op.drop_index(batch_op.f("ix_multipart_exports_multipart_model_id"))
            batch_op.drop_index(batch_op.f("ix_multipart_exports_job_id"))
            batch_op.drop_index(batch_op.f("ix_multipart_exports_expires_at"))

        op.drop_table("multipart_exports")
        with op.batch_alter_table("slicer_print_requests", schema=None) as batch_op:
            batch_op.drop_index(
                "ix_slicer_print_requests_waiting",
                sqlite_where=sa.text("state = 'waiting'"),
                postgresql_where=sa.text("state = 'waiting'"),
            )
            batch_op.drop_index(batch_op.f("ix_slicer_print_requests_user_id"))
            batch_op.drop_index(batch_op.f("ix_slicer_print_requests_printer_id"))
            batch_op.drop_index(batch_op.f("ix_slicer_print_requests_api_key_id"))

        op.drop_table("slicer_print_requests")
        op.drop_table("printer_failure_settings")
        with op.batch_alter_table("octoprint_key_requests", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_octoprint_key_requests_owner_user_id"))

        op.drop_table("octoprint_key_requests")
        op.drop_table("failure_detector")
        op.drop_table("automatic_promotions")
        op.drop_table("printer_discovery_settings")
        op.drop_table("printer_discovery_ranges")
        op.drop_table("printer_discovery_detectors")
        with op.batch_alter_table("discovered_printers", schema=None) as batch_op:
            batch_op.drop_index("uq_discovered_printers_provider_identity")

        op.drop_table("discovered_printers")
