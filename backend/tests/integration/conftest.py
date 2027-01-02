"""``tests/integration/`` — the real app in this process, no egress.

The default tier. SQLite with the production pragmas, real routers, real services, real
storage backend, real RBAC, real fixture files. The only things stood in for are the
outbound boundaries, and only by injection or by patching ``get_http_client`` where it is
used. The socket guard below makes that structural: a real connection fails the test, so a
test that needs one is a contract test and belongs in ``tests/contract/``.

**The `make_*` fixtures are the arrange step.** Each is a session-bound builder from
`tests/factories`, so a test says what state it needs and never threads `db_session`
through its setup. The builders are also importable for the places a fixture cannot
reach — another fixture, a `conftest.py`, a test with its own engine — and what belongs
in one is documented in `tests/factories/__init__.py`.

Adding a table to the app means adding its builder in the same PR: see
`.agents/skills/create-tests/references/tests/fixtures.md`.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial
from typing import Any, Callable

import pytest
from printstash_core.printers import LastRun
from sqlmodel import Session

from app.modules.printing.printer_provider import MoonrakerProvider
from tests import factories
from tests._guards import block_real_network  # noqa: F401 — autouse
from tests.factories.credentials import build_printer_camera
from tests.factories.protocols import (
    AGcodeArtifact,
    APrinterWithAQueue,
    GrantCameraRole,
    GrantRole,
    HeadersFor,
    MakeApiKey,
    MakeArtifactLink,
    MakeCapture,
    MakeCaptureSlot,
    MakeCollection,
    MakeCollectionShareLink,
    MakeCover,
    MakeCoverLease,
    MakeDerivative,
    MakeDerivativeGroupRegeneration,
    MakeDerivativeRegeneration,
    MakeDiscoveredPrinter,
    MakeDocument,
    MakeEmbeddingSpace,
    MakeExternalLibrary,
    MakeFailureAlert,
    MakeFailureDetector,
    MakeFailureSettings,
    MakeFailureWatch,
    MakeFilamentProfile,
    MakeFile,
    MakeGeometryFingerprint,
    MakeInboxItem,
    MakeIndexGeneration,
    MakeInferenceEndpoint,
    MakeIngestionScratchWindow,
    MakeIngestRequest,
    MakeJob,
    MakeMeshContinuation,
    MakeMetadata,
    MakeModel,
    MakeModelCover,
    MakeMultipartBuild,
    MakeMultipartBuildAttempt,
    MakeMultipartBuildConfirmation,
    MakeMultipartBuildPart,
    MakeMultipartModel,
    MakeMultipartModelStar,
    MakeMultipartPart,
    MakeNotificationDelivery,
    MakeOctoPrintKeyRequest,
    MakeOwnedStorageObject,
    MakePassageVector,
    MakePrinter,
    MakePrinterBedLabel,
    MakePrinterCamera,
    MakePrinterDispatchGrant,
    MakePrinterFile,
    MakePrinterMaintenanceLog,
    MakePrinterMaintenanceWindow,
    MakePrinterProfile,
    MakePrintJob,
    MakePrintPhoto,
    MakePrintRequest,
    MakePrintRequestJob,
    MakePrintReview,
    MakeProvenanceSource,
    MakeRevisionProject,
    MakeSearchDependency,
    MakeSearchExpansion,
    MakeSearchExpansionTerm,
    MakeSearchGenerationLease,
    MakeSearchIndexFailure,
    MakeSearchLexicalPosting,
    MakeSearchLexicalState,
    MakeSearchLexicalTerm,
    MakeSearchPassage,
    MakeSearchProjectionRequest,
    MakeSearchReconciliationState,
    MakeShareLink,
    MakeSimilarityCandidate,
    MakeSimilarityDecision,
    MakeSimilarityObservation,
    MakeSimilarityRun,
    MakeSliceRequest,
    MakeSourceArchive,
    MakeStorageConnection,
    MakeStoragePublicationLocator,
    MakeSubjectCaption,
    MakeSystemConfig,
    MakeTelegramBot,
    MakeTelegramButton,
    MakeTelegramChat,
    MakeTelegramPairing,
    MakeUser,
    MakeUserSearchPreferences,
    MakeVaultGeneration,
    MakeVaultMigration,
    MakeVaultMigrationObject,
    MakeWorkExecutor,
    MakeWorkFence,
    TagCollection,
    TagFile,
    UserHeaders,
)


def _bound(builder: Callable[..., object], session: Session) -> Any:
    """Bind a factory to this test's session so callers never pass one.

    Returns `Any` because `partial` erases the signature; each fixture then
    re-declares it through the matching protocol in `tests.factories.protocols`,
    which is what gives a test writer autocomplete and pyright a keyword to
    check. Keep a protocol in step with its builder in the same commit.
    """
    return partial(builder, session)


# --------------------------------------------------------------------------- #
# Identity and access
# --------------------------------------------------------------------------- #


@pytest.fixture
def make_user(db_session: Session) -> MakeUser:
    """A user who can log in. Not a superuser unless you say so.

    `auth_headers` is an admin superuser and proves nothing about the 403 half of
    any endpoint's contract, so every access-control row needs one of these.
    """
    return _bound(factories.build_user, db_session)


@pytest.fixture
def make_api_key(db_session: Session) -> MakeApiKey:
    """A key and the secret a client sends with it."""
    return _bound(factories.build_api_key, db_session)


@pytest.fixture
def headers_for() -> HeadersFor:
    """Bearer headers for an existing user, at the scope you name."""
    return factories.bearer


@pytest.fixture
def user_headers(make_user: MakeUser, headers_for: HeadersFor) -> UserHeaders:
    """Headers for a fresh non-superuser. Two identities means two calls.

    When the test also needs the row — to grant it a collection role, say — take
    `make_user` and `headers_for` instead.
    """

    def make(
        username: str | None = None,
        *,
        is_superuser: bool = False,
        scope: str = "write",
        password: str = factories.PASSWORD,
    ) -> dict[str, str]:
        user = make_user(username, superuser=is_superuser, password=password)
        return headers_for(user, scope=scope)

    return make


@pytest.fixture
def grant_role(db_session: Session) -> GrantRole:
    """Share a collection with a user, the way an admin would."""
    return _bound(factories.grant_collection_role, db_session)


@pytest.fixture
def grant_printer_role(db_session: Session) -> Any:
    """Give a user a role on one printer — separate from collection access."""
    return _bound(factories.grant_printer_role, db_session)


# --------------------------------------------------------------------------- #
# The library
# --------------------------------------------------------------------------- #


@pytest.fixture
def make_model_cover(db_session: Session) -> MakeModelCover:
    return _bound(factories.build_model_cover, db_session)


@pytest.fixture
def make_model(db_session: Session) -> MakeModel:
    """A library model. `trashed=True` puts it in the trash."""
    return _bound(factories.build_model, db_session)


@pytest.fixture
def make_multipart_model(db_session: Session) -> MakeMultipartModel:
    """A standalone empty multipart grouping."""
    return _bound(factories.build_multipart_model, db_session)


@pytest.fixture
def make_multipart_model_star(db_session: Session) -> MakeMultipartModelStar:
    """A user's favorite marker for a multipart set."""
    return _bound(factories.build_multipart_model_star, db_session)


@pytest.fixture
def make_file(db_session: Session) -> MakeFile:
    """An artifact under a model, at that model's next version."""
    return _bound(factories.build_file, db_session)


@pytest.fixture
def make_metadata(db_session: Session) -> MakeMetadata:
    """Slicer/mesh facts with coherent explicit volume evidence."""
    return _bound(factories.build_metadata, db_session)


@pytest.fixture
def make_collection(db_session: Session) -> MakeCollection:
    """A collection. Pass `parent` to keep the materialized path consistent."""
    return _bound(factories.build_collection, db_session)


@pytest.fixture
def make_tag(db_session: Session) -> Any:
    return _bound(factories.build_tag, db_session)


@pytest.fixture
def tag_model(db_session: Session) -> Any:
    """Attach an existing tag to a model."""
    return _bound(factories.tag_model, db_session)


@pytest.fixture
def tag_multipart_model(db_session: Session) -> Any:
    """Attach an existing tag directly to a multipart set."""
    return _bound(factories.tag_multipart_model, db_session)


@pytest.fixture
def tag_collection(db_session: Session) -> TagCollection:
    """Attach an existing tag directly to a collection."""
    return _bound(factories.tag_collection, db_session)


@pytest.fixture
def tag_file(db_session: Session) -> TagFile:
    """Attach an existing tag directly to an artifact."""
    return _bound(factories.tag_file, db_session)


# --------------------------------------------------------------------------- #
# The fleet
# --------------------------------------------------------------------------- #


@pytest.fixture
def make_printer(db_session: Session) -> MakePrinter:
    """A configured, ready printer. Name the provider and its credentials follow."""
    return _bound(factories.build_printer, db_session)


@pytest.fixture
def make_printer_dispatch_grant(db_session: Session) -> MakePrinterDispatchGrant:
    """Permission to send to a printer at the connection it has now."""
    return _bound(factories.build_printer_dispatch_grant, db_session)


@pytest.fixture
def make_discovered_printer(db_session: Session) -> MakeDiscoveredPrinter:
    """A printer found on the network that nobody has added."""
    return _bound(factories.build_discovered_printer, db_session)


@pytest.fixture
def make_printer_bed_label(db_session: Session) -> MakePrinterBedLabel:
    """The label that works on a printer."""
    return _bound(factories.build_printer_bed_label, db_session)


@pytest.fixture
def make_octoprint_key_request(db_session: Session) -> MakeOctoPrintKeyRequest:
    """A key somebody asked OctoPrint for while adding a printer."""
    return _bound(factories.build_octoprint_key_request, db_session)


@pytest.fixture
def make_printer_file(db_session: Session) -> MakePrinterFile:
    """A file the printer reports having on its own storage."""
    return _bound(factories.build_printer_file, db_session)


@pytest.fixture
def make_print_job(db_session: Session) -> MakePrintJob:
    """A print job for an artifact; its model is derived from the artifact."""
    return _bound(factories.build_print_job, db_session)


@pytest.fixture
def make_failure_detector(db_session: Session) -> MakeFailureDetector:
    """The vault's failure detector, at an address that does not resolve."""
    return _bound(factories.build_failure_detector, db_session)


@pytest.fixture
def make_failure_settings(db_session: Session) -> MakeFailureSettings:
    """The failure-alert switch of a printer."""
    return _bound(factories.build_failure_settings, db_session)


@pytest.fixture
def make_failure_watch(db_session: Session) -> MakeFailureWatch:
    """What has been seen so far of one watched print."""
    return _bound(factories.build_failure_watch, db_session)


@pytest.fixture
def make_failure_alert(db_session: Session) -> MakeFailureAlert:
    """An open alert about a print."""
    return _bound(factories.build_failure_alert, db_session)


@pytest.fixture
def make_print_photo(db_session: Session) -> MakePrintPhoto:
    """The record of one camera photo of an attempt, without its bytes."""
    return _bound(factories.build_print_photo, db_session)


@pytest.fixture
def make_revision_project(db_session: Session) -> MakeRevisionProject:
    """The record of a Revision's slicer project, without its bytes."""
    return _bound(factories.build_revision_project, db_session)


@pytest.fixture
def make_slice_request(db_session: Session) -> MakeSliceRequest:
    """A queued plate scoped to an owner and an STL Artifact."""
    return _bound(factories.build_slice_request, db_session)


@pytest.fixture
def make_print_review(db_session: Session) -> MakePrintReview:
    """What a person said about a completed print."""
    return _bound(factories.build_print_review, db_session)


@pytest.fixture
def make_printer_camera(db_session: Session) -> MakePrinterCamera:
    """An enabled camera on a printer."""
    return _bound(build_printer_camera, db_session)


@pytest.fixture
def grant_camera_role(db_session: Session) -> GrantCameraRole:
    """Let a user see a printer's camera — separate from any printer role."""
    return _bound(factories.grant_camera_role, db_session)


# --------------------------------------------------------------------------- #
# Provenance
# --------------------------------------------------------------------------- #


@pytest.fixture
def make_provenance_source(db_session: Session) -> MakeProvenanceSource:
    """One remote source a model was captured from."""
    return _bound(factories.build_provenance_source, db_session)


@pytest.fixture
def make_capture(db_session: Session) -> MakeCapture:
    """One snapshot in a source's append-only capture history."""
    return _bound(factories.build_capture, db_session)


@pytest.fixture
def make_artifact_link(db_session: Session) -> MakeArtifactLink:
    """Attach a source-file identity to an artifact."""
    return _bound(factories.build_artifact_link, db_session)


@pytest.fixture
def make_cover(db_session: Session) -> MakeCover:
    """A source's cover row, without publishing its bytes."""
    return _bound(factories.build_cover, db_session)


@pytest.fixture
def make_cover_lease(db_session: Session) -> MakeCoverLease:
    """The lease of a cover an earlier release never finished publishing."""
    return _bound(factories.build_cover_lease, db_session)


# --------------------------------------------------------------------------- #
# Capture pipeline
# --------------------------------------------------------------------------- #


@pytest.fixture
def make_inbox_item(db_session: Session) -> MakeInboxItem:
    """A pending import. Its manifest carries a complete `source` block."""
    return _bound(factories.build_inbox_item, db_session)


@pytest.fixture
def make_capture_slot(db_session: Session) -> MakeCaptureSlot:
    """An upload slot. `uploaded=True` is the state the import path looks for."""
    return _bound(factories.build_capture_slot, db_session)


@pytest.fixture
def make_inbox_result(db_session: Session) -> Any:
    """One per-selection outcome of an import."""
    return _bound(factories.build_inbox_result, db_session)


# --------------------------------------------------------------------------- #
# Operational
# --------------------------------------------------------------------------- #


@pytest.fixture
def make_external_library(db_session: Session) -> MakeExternalLibrary:
    """A mirrored NAS folder. `scanning=True` holds a live scan claim."""
    return _bound(factories.build_external_library, db_session)


@pytest.fixture
def make_source_archive(db_session: Session) -> MakeSourceArchive:
    """An archive a scan listed; no *collection* files it at the root."""
    return _bound(factories.build_source_archive, db_session)


@pytest.fixture
def make_document(db_session: Session) -> MakeDocument:
    """A document; the builder fills the field set matching its `kind`."""
    return _bound(factories.build_document, db_session)


@pytest.fixture
def make_storage_publication_locator(
    db_session: Session,
) -> MakeStoragePublicationLocator:
    """The stable anchor shared by every publication at a storage locator."""
    return _bound(factories.build_storage_publication_locator, db_session)


@pytest.fixture
def make_owned_storage_object(db_session: Session) -> MakeOwnedStorageObject:
    """An ownership ledger row with an explicit proof state and identity."""
    return _bound(factories.build_owned_storage_object, db_session)


@pytest.fixture
def make_blocked_backup_deletion(db_session: Session) -> Any:
    """A remote backup deletion an earlier release stopped by mistake."""
    return _bound(factories.build_blocked_backup_deletion, db_session)


@pytest.fixture
def transactions(db_session: Session) -> Iterator[list[str]]:
    """One entry per transaction the application database begins from here on."""
    from sqlalchemy import event

    begun: list[str] = []

    def record(_connection) -> None:
        begun.append("begin")

    target = db_session.get_bind()
    event.listen(target, "begin", record)
    yield begun
    event.remove(target, "begin", record)


@pytest.fixture
def make_job(db_session: Session) -> MakeJob:
    """A Job of a registered definition; terminal states carry ``finished_at``."""
    return _bound(factories.build_job, db_session)


@pytest.fixture
def make_ingest_request(db_session: Session) -> MakeIngestRequest:
    """An accepted ingest request together with the queued Job that owns it."""
    return _bound(factories.build_ingest_request, db_session)


@pytest.fixture
def make_derivative_regeneration(db_session: Session) -> MakeDerivativeRegeneration:
    """A "regenerate all" for one derivative kind, across every producer."""
    return _bound(factories.build_derivative_regeneration, db_session)


@pytest.fixture
def make_derivative_group_regeneration(
    db_session: Session,
) -> MakeDerivativeGroupRegeneration:
    return _bound(factories.build_derivative_group_regeneration, db_session)


@pytest.fixture
def make_derivative(db_session: Session) -> MakeDerivative:
    """A derivative row at the kind's current recipe; ``exhausted`` gives up."""
    return _bound(factories.build_derivative, db_session)


@pytest.fixture
def make_work_fence(db_session: Session) -> MakeWorkFence:
    """A fence held by another process, live or ``expired``."""
    return _bound(factories.build_work_fence, db_session)


@pytest.fixture
def make_work_executor(db_session: Session) -> MakeWorkExecutor:
    """Another job-running process, heartbeating or ``stale``."""
    return _bound(factories.build_work_executor, db_session)


@pytest.fixture
def make_artifact_upload(db_session: Session) -> Any:
    return _bound(factories.build_artifact_upload, db_session)


@pytest.fixture
def make_vault_migration(db_session: Session) -> MakeVaultMigration:
    return _bound(factories.build_vault_migration, db_session)


@pytest.fixture
def make_vault_migration_object(db_session: Session) -> MakeVaultMigrationObject:
    return _bound(factories.build_vault_migration_object, db_session)


@pytest.fixture
def make_vault_generation(db_session: Session) -> MakeVaultGeneration:
    return _bound(factories.build_vault_generation, db_session)


@pytest.fixture
def make_artifact_upload_part(db_session: Session) -> Any:
    return _bound(factories.build_artifact_upload_part, db_session)


@pytest.fixture
def make_audit_run(db_session: Session) -> Any:
    return _bound(factories.build_audit_run, db_session)


@pytest.fixture
def make_audit_finding(db_session: Session) -> Any:
    """One audit finding. An open namespace escape is a switch, not a record."""
    return _bound(factories.build_audit_finding, db_session)


@pytest.fixture
def make_share_link(db_session: Session) -> MakeShareLink:
    """A public link. Pass the raw token to endpoints; this stores only its hash."""
    return _bound(factories.build_share_link, db_session)


@pytest.fixture
def make_collection_share_link(db_session: Session) -> MakeCollectionShareLink:
    """A public Collection link. Give the user whose view it shows."""
    return _bound(factories.build_collection_share_link, db_session)


@pytest.fixture
def make_print_request(db_session: Session) -> MakePrintRequest:
    return _bound(factories.build_print_request, db_session)


@pytest.fixture
def make_print_request_job(db_session: Session) -> MakePrintRequestJob:
    return _bound(factories.build_print_request_job, db_session)


@pytest.fixture
def make_printer_profile(db_session: Session) -> MakePrinterProfile:
    return _bound(factories.build_printer_profile, db_session)


@pytest.fixture
def make_filament_profile(db_session: Session) -> MakeFilamentProfile:
    return _bound(factories.build_filament_profile, db_session)


@pytest.fixture
def make_notification_channel(db_session: Session) -> Any:
    """A channel. Name its events or it is subscribed to nothing."""
    return _bound(factories.build_notification_channel, db_session)


@pytest.fixture
def make_system_config(db_session: Session) -> MakeSystemConfig:
    """A persisted runtime configuration row for startup/overlay tests."""
    return _bound(factories.build_system_config, db_session)


@pytest.fixture
def make_storage_connection(db_session: Session) -> MakeStorageConnection:
    """One reusable remote location, selected for both backup modes by default."""
    return _bound(factories.build_storage_connection, db_session)


# --------------------------------------------------------------------------- #
# Scenarios — promoted only once three files needed the same shape.
# See `tests/factories/scenarios.py` for the promotion rules.
# --------------------------------------------------------------------------- #


@pytest.fixture
def a_gcode_artifact(db_session: Session) -> AGcodeArtifact:
    """A model with one recommended, known-good G-code revision."""
    return _bound(factories.a_gcode_artifact, db_session)


@pytest.fixture
def a_printer_with_a_queue(db_session: Session) -> APrinterWithAQueue:
    """A ready printer with queued jobs in a defined order."""
    return _bound(factories.a_printer_with_a_queue, db_session)


@pytest.fixture
def a_member_who_can_see_one_collection(db_session: Session) -> Any:
    """A non-superuser, one model they can reach, one they cannot."""
    return _bound(factories.a_member_who_can_see_one_collection, db_session)


# --------------------------------------------------------------------------- #
# Environments
# --------------------------------------------------------------------------- #


# Re-exported for the tests that annotate a fixture parameter: importing the
# protocol from the conftest that provides the fixture keeps the two together.
__all__ = [
    "AGcodeArtifact",
    "APrinterWithAQueue",
    "GrantRole",
    "HeadersFor",
    "MakeArtifactLink",
    "MakeCapture",
    "MakeCaptureSlot",
    "MakeCollection",
    "MakeCover",
    "MakeCoverLease",
    "MakeDocument",
    "MakeExternalLibrary",
    "MakeFile",
    "MakeMetadata",
    "MakeInboxItem",
    "MakeModel",
    "MakeModelCover",
    "MakeMultipartModel",
    "MakeMultipartModelStar",
    "MakeOwnedStorageObject",
    "MakeStoragePublicationLocator",
    "GrantCameraRole",
    "MakePrintJob",
    "MakePrintPhoto",
    "MakePrintReview",
    "MakeFailureAlert",
    "MakeFailureDetector",
    "MakeFailureSettings",
    "MakeFailureWatch",
    "MakeTelegramBot",
    "MakeTelegramButton",
    "MakeTelegramChat",
    "MakeTelegramPairing",
    "MakePrinterCamera",
    "MakePrinter",
    "MakePrinterDispatchGrant",
    "MakeDiscoveredPrinter",
    "MakePrinterFile",
    "MakeProvenanceSource",
    "MakeCollectionShareLink",
    "MakePrintRequest",
    "MakePrintRequestJob",
    "MakeShareLink",
    "MakeSystemConfig",
    "MakeStorageConnection",
    "MakeUser",
    "MakeVaultMigration",
    "MakeVaultMigrationObject",
    "MakeVaultGeneration",
    "UserHeaders",
    "a_member_who_can_see_one_collection",
    "a_gcode_artifact",
    "a_printer_with_a_queue",
    "block_real_network",
    "grant_printer_role",
    "grant_role",
    "headers_for",
    "make_artifact_link",
    "make_artifact_upload",
    "make_artifact_upload_part",
    "make_audit_policy",
    "make_audit_event",
    "make_audit_finding",
    "make_audit_run",
    "make_derivative",
    "make_mesh_continuation",
    "make_ingest_request",
    "make_job",
    "make_work_executor",
    "make_work_fence",
    "make_capture",
    "make_capture_slot",
    "make_collection",
    "make_cover",
    "make_cover_lease",
    "make_document",
    "make_external_library",
    "make_file",
    "make_filament_profile",
    "make_printer_profile",
    "make_inbox_item",
    "make_inbox_result",
    "make_metadata",
    "make_model",
    "make_model_cover",
    "make_multipart_model",
    "make_multipart_model_star",
    "make_notification_channel",
    "make_owned_storage_object",
    "make_storage_publication_locator",
    "grant_camera_role",
    "make_failure_alert",
    "make_failure_detector",
    "make_failure_settings",
    "make_failure_watch",
    "make_telegram_bot",
    "make_telegram_button",
    "make_telegram_chat",
    "make_telegram_pairing",
    "make_print_job",
    "make_print_photo",
    "make_revision_project",
    "make_slice_request",
    "make_printer_camera",
    "make_printer",
    "make_printer_dispatch_grant",
    "make_printer_file",
    "make_provenance_source",
    "make_share_link",
    "make_system_config",
    "make_storage_connection",
    "make_tag",
    "make_user",
    "make_vault_migration",
    "make_vault_migration_object",
    "make_vault_generation",
    "tag_model",
    "tag_collection",
    "tag_file",
    "user_headers",
]


@pytest.fixture
def make_multipart_part(db_session: Session) -> MakeMultipartPart:
    """Session-bound manufacturing history builder."""
    return _bound(factories.build_multipart_part, db_session)


@pytest.fixture
def make_multipart_build(db_session: Session) -> MakeMultipartBuild:
    """Session-bound manufacturing history builder."""
    return _bound(factories.build_multipart_build, db_session)


@pytest.fixture
def make_multipart_build_part(db_session: Session) -> MakeMultipartBuildPart:
    """Session-bound manufacturing history builder."""
    return _bound(factories.build_multipart_build_part, db_session)


@pytest.fixture
def make_multipart_build_attempt(db_session: Session) -> MakeMultipartBuildAttempt:
    """Session-bound manufacturing history builder."""
    return _bound(factories.build_multipart_build_attempt, db_session)


@pytest.fixture
def make_multipart_build_confirmation(
    db_session: Session,
) -> MakeMultipartBuildConfirmation:
    """Session-bound manufacturing history builder."""
    return _bound(factories.build_multipart_build_confirmation, db_session)


@pytest.fixture
def make_audit_policy(db_session: Session) -> Any:
    return _bound(factories.build_audit_policy, db_session)


@pytest.fixture
def make_audit_event(db_session: Session) -> Any:
    return _bound(factories.build_audit_event, db_session)


@pytest.fixture
def make_capacity_reservation(db_session):
    return _bound(factories.build_capacity_reservation, db_session)


@pytest.fixture
def make_storage_inventory_sample(db_session):
    return _bound(factories.build_storage_inventory_sample, db_session)


@pytest.fixture
def make_capacity_lock(db_session):
    return _bound(factories.build_capacity_lock, db_session)


@pytest.fixture
def make_geometry_fingerprint(db_session: Session) -> MakeGeometryFingerprint:
    return _bound(factories.build_geometry_fingerprint, db_session)


@pytest.fixture
def make_similarity_run(db_session: Session) -> MakeSimilarityRun:
    return _bound(factories.build_similarity_run, db_session)


@pytest.fixture
def make_similarity_candidate(db_session: Session) -> MakeSimilarityCandidate:
    return _bound(factories.build_similarity_candidate, db_session)


@pytest.fixture
def make_similarity_observation(db_session: Session) -> MakeSimilarityObservation:
    return _bound(factories.build_similarity_observation, db_session)


@pytest.fixture
def make_similarity_decision(db_session: Session) -> MakeSimilarityDecision:
    return _bound(factories.build_similarity_decision, db_session)


@pytest.fixture
def make_embedding_space(db_session: Session) -> MakeEmbeddingSpace:
    return _bound(factories.build_embedding_space, db_session)


@pytest.fixture
def make_index_generation(db_session: Session) -> MakeIndexGeneration:
    return _bound(factories.build_index_generation, db_session)


@pytest.fixture
def make_passage_vector(db_session: Session) -> MakePassageVector:
    return _bound(factories.build_passage_vector, db_session)


@pytest.fixture
def make_search_expansion(db_session: Session) -> MakeSearchExpansion:
    return _bound(factories.build_search_expansion, db_session)


@pytest.fixture
def make_search_expansion_term(db_session: Session) -> MakeSearchExpansionTerm:
    return _bound(factories.build_search_expansion_term, db_session)


@pytest.fixture
def make_search_passage(db_session: Session) -> MakeSearchPassage:
    return _bound(factories.build_search_passage, db_session)


@pytest.fixture
def make_subject_caption(db_session: Session) -> MakeSubjectCaption:
    return _bound(factories.build_subject_caption, db_session)


@pytest.fixture
def make_inference_endpoint(db_session: Session) -> MakeInferenceEndpoint:
    return _bound(factories.build_inference_endpoint, db_session)


@pytest.fixture
def make_search_index_failure(db_session: Session) -> MakeSearchIndexFailure:
    return _bound(factories.build_search_index_failure, db_session)


@pytest.fixture
def make_search_generation_lease(db_session: Session) -> MakeSearchGenerationLease:
    return _bound(factories.build_search_generation_lease, db_session)


__all__ += [
    "make_geometry_fingerprint",
    "make_similarity_run",
    "make_similarity_candidate",
    "make_similarity_observation",
    "make_similarity_decision",
    "make_embedding_space",
    "make_index_generation",
    "make_passage_vector",
    "make_search_passage",
    "make_search_expansion",
    "make_search_expansion_term",
    "make_subject_caption",
    "make_user_search_preferences",
]


@pytest.fixture
def make_search_dependency(db_session: Session) -> MakeSearchDependency:
    return _bound(factories.build_search_dependency, db_session)


@pytest.fixture
def make_search_reconciliation_state(
    db_session: Session,
) -> MakeSearchReconciliationState:
    return _bound(factories.build_search_reconciliation_state, db_session)


__all__ += ["make_search_dependency", "make_search_reconciliation_state"]


@pytest.fixture
def make_search_lexical_state(db_session: Session) -> MakeSearchLexicalState:
    return _bound(factories.build_search_lexical_state, db_session)


@pytest.fixture
def make_search_lexical_term(db_session: Session) -> MakeSearchLexicalTerm:
    return _bound(factories.build_search_lexical_term, db_session)


@pytest.fixture
def make_search_lexical_posting(db_session: Session) -> MakeSearchLexicalPosting:
    return _bound(factories.build_search_lexical_posting, db_session)


__all__ += [
    "make_search_lexical_state",
    "make_search_lexical_term",
    "make_search_lexical_posting",
]


@pytest.fixture
def make_user_search_preferences(db_session: Session) -> MakeUserSearchPreferences:
    return _bound(factories.build_user_search_preferences, db_session)


@pytest.fixture
def make_search_projection_request(db_session: Session) -> MakeSearchProjectionRequest:
    return _bound(factories.build_search_projection_request, db_session)


__all__ += ["make_search_projection_request"]


@pytest.fixture
def make_mesh_continuation(db_session: Session) -> MakeMeshContinuation:
    """Pending optional mesh analysis with a canonical current source snapshot."""
    return _bound(factories.build_mesh_continuation, db_session)


@pytest.fixture
def make_ingestion_scratch_window(db_session: Session) -> MakeIngestionScratchWindow:
    return _bound(factories.build_ingestion_scratch_window, db_session)


@pytest.fixture
def make_printer_maintenance_window(
    db_session: Session,
) -> MakePrinterMaintenanceWindow:
    return _bound(factories.build_printer_maintenance_window, db_session)


@pytest.fixture
def make_printer_maintenance_log(db_session: Session) -> MakePrinterMaintenanceLog:
    return _bound(factories.build_printer_maintenance_log, db_session)


@pytest.fixture
def make_notification_delivery(db_session: Session) -> MakeNotificationDelivery:
    return _bound(factories.build_notification_delivery, db_session)


@pytest.fixture
def make_telegram_bot(db_session: Session) -> MakeTelegramBot:
    """The vault's Telegram bot."""
    return _bound(factories.build_telegram_bot, db_session)


@pytest.fixture
def make_telegram_chat(db_session: Session) -> MakeTelegramChat:
    """A linked chat with its channel: somebody's private one, or a group."""
    return _bound(factories.build_telegram_chat, db_session)


@pytest.fixture
def make_telegram_button(db_session: Session) -> MakeTelegramButton:
    """A button on a message of the bot."""
    return _bound(factories.build_telegram_button, db_session)


@pytest.fixture
def make_telegram_pairing(db_session: Session) -> MakeTelegramPairing:
    """An unused invitation to link a chat."""
    return _bound(factories.build_telegram_pairing, db_session)


def _drop_planner_statistics(session: Session) -> None:
    """Delete the statistics and make the connection read its schema again.

    ``ANALYZE sqlite_schema`` is not enough: older releases, 3.46 for one, forget
    the index statistics but keep the row count they estimated for each table.
    """
    connection = session.connection()
    if connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_schema WHERE name = 'sqlite_stat1'"
    ).first():
        connection.exec_driver_sql("DELETE FROM sqlite_stat1")
        session.commit()
        session.connection().exec_driver_sql("PRAGMA writable_schema=RESET")
    session.commit()


@pytest.fixture
def no_planner_statistics(db_session: Session) -> Iterator[None]:
    """Start from an installed vault's planner, which has no statistics.

    Other tests ANALYZE the shared database and the per-test wipe keeps
    ``sqlite_stat1``, so their estimates for empty tables would pick this plan.
    """
    _drop_planner_statistics(db_session)
    yield
    _drop_planner_statistics(db_session)


@pytest.fixture
def bound_similarity() -> Iterator[None]:
    """Let library filters see Similar Models, as the composed application does."""
    from app.modules.library.model_views import extensions
    from app.modules.similarity import projections

    previous = extensions._annotations
    extensions.bind_annotations(projections)
    yield
    extensions.bind_annotations(previous)


@pytest.fixture
def moonraker_that_has_not_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the question asked before each start, as a new printer would."""

    async def last_run(_provider: MoonrakerProvider) -> LastRun:
        return LastRun(state="standby", filename=None, history_empty=True)

    monkeypatch.setattr(MoonrakerProvider, "last_run", last_run)
