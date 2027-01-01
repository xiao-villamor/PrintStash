"""Row builders and named scenarios — the arrange step for the whole suite.

Every builder here takes an explicit `Session` first and **commits**. Most tests
never import them directly: `tests/integration/conftest.py` exposes the
session-bound ones as `make_*` fixtures, so a test writes `make_model("Bracket")`
and never threads a session through its arrange step. Import from here when you
need a builder somewhere a fixture cannot reach — inside another fixture, in a
`conftest.py`, or from a test that manages its own engine.

**What belongs in a builder.** One row, and the *state* a caller cares about
named as a keyword rather than as the column that encodes it: `trashed=True`
rather than `deleted_at=utcnow()`, `provider=BAMBU_LAN` rather than four
credential fields, `scanning=True` rather than a token plus an expiry plus a job
id. Where a keyword exists, it is because getting the encoding wrong produces a
row that inserts cleanly and is then invisible to the code under test — a silent
false pass, not a failure.

**What does not.** Anything that is only true for one test. Every builder takes
`**overrides` straight through to the model, so a one-off field is set at the
call site where the reader can see it, and the builder stays readable for the
next person.

`storage` covers the delete paths: `build_stored_file` writes bytes *and* the
ownership receipt that lets a purge proceed, `build_unowned_file` writes bytes
with no receipt — the "somebody else's mounted library" case every purge must
refuse. Those two are different scenarios, not a complete and an incomplete
fixture, and confusing them is a silent false pass in the most dangerous place in
the codebase.

`content` is the other half: byte builders for the *file content* a test uploads
or parses (`content.png()`, `content.gcode()`, `content.zip_bytes()`), which touch
no database. Prefer a real slicer file from `tests/fixtures/` when one will do;
reach for a builder when the test needs content shaped a particular way — over a
size limit, deliberately malformed, a PNG that lies about its dimensions.

**Rows nothing may save.** A few builders return a row and deliberately do not
commit it, because the row's *absence* from the database is the thing under test —
`detached_model`, `detached_file` and `detached_collection` feed the guards that
must refuse an id-less row, and a purge that reasoned about one would delete bytes
it has no record of. Separately, `printer_config`, `user_config` and
`print_job_config` are the configuration half of their builders without the
persistence: the contract tier has no session at all, and several pure functions
take a row and return a decision about it. `build_printer` is `printer_config`
plus `save`, so the two can never disagree about what a Bambu printer needs.

Layout mirrors the domain, not the tables: `identity` (who is asking),
`library` (models and artifacts), `printers` (the fleet), `provenance` (where a
model came from), `capture` (the inbox pipeline), `ops` (everything operational).
`scenarios` holds multi-row shapes promoted once three files needed them; read
its docstring before adding one.

Full guidance: `.agents/skills/create-tests/references/tests/fixtures.md`.
"""

from __future__ import annotations

from tests.factories import content
from tests.factories._support import (
    nth,
    reject_aliases,
    reset_counters,
    save,
    unique_hash,
)
from tests.factories.capture import (
    build_capture_slot,
    build_inbox_item,
    build_inbox_result,
    capture_source,
    manifest_for_source,
)
from tests.factories.failure_alerts import (
    build_failure_alert,
    build_failure_detector,
    build_failure_settings,
    build_failure_watch,
)
from tests.factories.identity import (
    PASSWORD,
    bearer,
    build_api_key,
    build_user,
    grant_camera_role,
    grant_collection_role,
    grant_printer_role,
    user_config,
)
from tests.factories.inference import (
    build_inference_endpoint as build_inference_endpoint,
)
from tests.factories.ingestion_scratch import build_ingestion_scratch_window
from tests.factories.library import (
    build_collection,
    build_design_version,
    build_file,
    build_metadata,
    build_model,
    build_model_cover,
    build_multipart_model,
    build_multipart_model_star,
    build_tag,
    design_version_id_for,
    detached_collection,
    detached_file,
    detached_model,
    tag_collection,
    tag_file,
    tag_model,
    tag_multipart_model,
)
from tests.factories.manufacturing import (
    build_multipart_build,
    build_multipart_build_attempt,
    build_multipart_build_confirmation,
    build_multipart_build_part,
    build_multipart_part,
)
from tests.factories.ops import (
    build_artifact_upload,
    build_artifact_upload_part,
    build_audit_event,
    build_audit_finding,
    build_audit_policy,
    build_audit_run,
    build_backup_destination_result,
    build_backup_retry_attempt,
    build_backup_run,
    build_collection_share_link,
    build_derivative,
    build_derivative_group_regeneration,
    build_derivative_regeneration,
    build_discovery_directory,
    build_discovery_entry,
    build_discovery_inventory,
    build_document,
    build_external_library,
    build_failure_domain_declaration,
    build_filament_profile,
    build_ingest_request,
    build_ingestion_entry,
    build_job,
    build_library_observation,
    build_mesh_continuation,
    build_notification_channel,
    build_print_request,
    build_print_request_job,
    build_printer_profile,
    build_restore_marker,
    build_share_link,
    build_source_archive,
    build_storage_connection,
    build_system_config,
    build_work_executor,
    build_work_fence,
)
from tests.factories.print_photos import (
    build_print_photo,
    build_stored_print_photo,
    jpeg_bytes,
)
from tests.factories.print_reviews import build_print_review
from tests.factories.printers import (
    build_discovered_printer,
    build_history_sync,
    build_material_requirement,
    build_material_slot,
    build_notification_delivery,
    build_octoprint_key_request,
    build_print_job,
    build_printer,
    build_printer_bed_label,
    build_printer_dispatch_grant,
    build_printer_file,
    build_printer_maintenance_log,
    build_printer_maintenance_window,
    build_printer_tool,
    print_job_config,
    printer_config,
)
from tests.factories.provenance import (
    build_artifact_link,
    build_capture,
    build_cover,
    build_cover_lease,
    build_provenance_source,
    leave_unadopted_cover,
    publish_source_cover,
)
from tests.factories.revision_projects import (
    build_revision_project,
    build_stored_revision_project,
    project_bytes,
)
from tests.factories.scenarios import (
    a_gcode_artifact,
    a_member_who_can_see_one_collection,
    a_printer_with_a_queue,
    a_stored_gcode_artifact,
)
from tests.factories.search import build_search_dependency as build_search_dependency
from tests.factories.search import build_search_expansion as build_search_expansion
from tests.factories.search import (
    build_search_expansion_term as build_search_expansion_term,
)
from tests.factories.search import (
    build_search_generation_lease as build_search_generation_lease,
)
from tests.factories.search import (
    build_search_index_failure as build_search_index_failure,
)
from tests.factories.search import (
    build_search_lexical_posting as build_search_lexical_posting,
)
from tests.factories.search import (
    build_search_lexical_state as build_search_lexical_state,
)
from tests.factories.search import (
    build_search_lexical_term as build_search_lexical_term,
)
from tests.factories.search import build_search_passage as build_search_passage
from tests.factories.search import (
    build_search_projection_request as build_search_projection_request,
)
from tests.factories.search import (
    build_search_reconciliation_state as build_search_reconciliation_state,
)
from tests.factories.search import build_subject_caption as build_subject_caption
from tests.factories.search import (
    build_user_search_preferences as build_user_search_preferences,
)
from tests.factories.similarity import (
    build_embedding_space,
    build_geometry_fingerprint,
    build_index_generation,
    build_passage_vector,
    build_similarity_candidate,
    build_similarity_decision,
    build_similarity_observation,
    build_similarity_run,
    surface_cloud_blob,
)
from tests.factories.slice_requests import build_slice_request
from tests.factories.storage import (
    build_blocked_backup_deletion,
    build_owned_storage_object,
    build_storage_delete_intent,
    build_storage_publication_locator,
    build_stored_file,
    build_unowned_file,
    store_owned_bytes,
)
from tests.factories.telegram import (
    build_telegram_bot,
    build_telegram_button,
    build_telegram_chat,
    build_telegram_pairing,
)
from tests.factories.vault_migrations import (
    build_vault_generation,
    build_vault_migration,
    build_vault_migration_object,
)

__all__ = [
    "build_failure_alert",
    "build_failure_detector",
    "build_failure_settings",
    "build_failure_watch",
    "build_telegram_bot",
    "build_telegram_button",
    "build_telegram_chat",
    "build_telegram_pairing",
    "build_vault_generation",
    "build_vault_migration",
    "build_vault_migration_object",
    "build_multipart_part",
    "build_multipart_build",
    "build_multipart_build_part",
    "build_multipart_build_attempt",
    "build_multipart_build_confirmation",
    "build_failure_domain_declaration",
    "PASSWORD",
    "a_member_who_can_see_one_collection",
    "a_gcode_artifact",
    "a_stored_gcode_artifact",
    "a_printer_with_a_queue",
    "bearer",
    "build_artifact_link",
    "build_artifact_upload",
    "build_artifact_upload_part",
    "build_audit_policy",
    "build_audit_event",
    "build_audit_finding",
    "build_audit_run",
    "build_derivative",
    "build_mesh_continuation",
    "build_derivative_group_regeneration",
    "build_derivative_regeneration",
    "build_ingest_request",
    "build_job",
    "build_work_executor",
    "build_work_fence",
    "build_capture",
    "build_capture_slot",
    "build_collection",
    "build_cover",
    "build_cover_lease",
    "build_document",
    "build_external_library",
    "build_source_archive",
    "build_discovery_inventory",
    "build_discovery_directory",
    "build_discovery_entry",
    "build_library_observation",
    "build_design_version",
    "design_version_id_for",
    "build_file",
    "build_filament_profile",
    "build_printer_profile",
    "build_inbox_item",
    "build_inbox_result",
    "build_material_requirement",
    "build_material_slot",
    "build_metadata",
    "build_model",
    "build_model_cover",
    "build_multipart_model",
    "build_multipart_model_star",
    "build_owned_storage_object",
    "build_notification_channel",
    "build_restore_marker",
    "build_history_sync",
    "build_print_job",
    "build_discovered_printer",
    "build_octoprint_key_request",
    "build_printer_bed_label",
    "build_print_photo",
    "build_print_review",
    "build_stored_print_photo",
    "build_revision_project",
    "build_slice_request",
    "build_stored_revision_project",
    "project_bytes",
    "jpeg_bytes",
    "build_printer",
    "build_printer_dispatch_grant",
    "build_printer_file",
    "build_printer_tool",
    "build_printer_maintenance_window",
    "build_printer_maintenance_log",
    "build_notification_delivery",
    "build_provenance_source",
    "build_collection_share_link",
    "build_print_request",
    "build_print_request_job",
    "build_share_link",
    "build_system_config",
    "build_storage_connection",
    "build_backup_run",
    "build_backup_destination_result",
    "build_backup_retry_attempt",
    "build_stored_file",
    "build_blocked_backup_deletion",
    "build_storage_delete_intent",
    "build_storage_publication_locator",
    "build_tag",
    "build_unowned_file",
    "build_api_key",
    "build_user",
    "detached_collection",
    "detached_file",
    "detached_model",
    "capture_source",
    "content",
    "grant_camera_role",
    "grant_collection_role",
    "print_job_config",
    "printer_config",
    "user_config",
    "grant_printer_role",
    "manifest_for_source",
    "nth",
    "reject_aliases",
    "reset_counters",
    "save",
    "store_owned_bytes",
    "tag_model",
    "tag_multipart_model",
    "tag_collection",
    "tag_file",
    "unique_hash",
    "leave_unadopted_cover",
    "publish_source_cover",
]
from tests.factories.capacity import (
    build_capacity_lock,
    build_capacity_reservation,
    build_storage_inventory_sample,
)

__all__ += [
    "build_capacity_lock",
    "build_capacity_reservation",
    "build_storage_inventory_sample",
]


__all__ += [
    "build_embedding_space",
    "build_geometry_fingerprint",
    "build_index_generation",
    "build_passage_vector",
    "build_search_passage",
    "build_search_expansion",
    "build_search_expansion_term",
    "build_subject_caption",
    "build_user_search_preferences",
    "build_inference_endpoint",
    "build_search_dependency",
    "build_search_reconciliation_state",
    "build_similarity_candidate",
    "build_similarity_decision",
    "build_similarity_observation",
    "build_similarity_run",
    "surface_cloud_blob",
]

__all__ += [
    "build_search_lexical_state",
    "build_search_lexical_term",
    "build_search_lexical_posting",
]


__all__ += ["build_search_projection_request"]

__all__ += ["build_ingestion_entry"]

__all__ += ["build_ingestion_scratch_window"]
