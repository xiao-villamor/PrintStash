"""Gap-fill for app.modules.printing.printer_jobs: transfer_artifact's storage-error
branch, _dispatch_claimed's dependency/capability/readiness guards, and one
dispatch slice (drain until nothing is eligible, end on a bad claim, respect
the slice budget).

test_fleet_api.py already covers the happy path and the generic
except-wraps-into-FAILED branch (a real connection failure to a fake host);
this file targets the specific guard clauses in between.
"""

from __future__ import annotations

import asyncio
import hashlib
import struct
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from printstash_core.printers import Capability, LastRun, PrintArtifactFormat
from sqlmodel import Session

from app.db.models import (
    CollectionRole,
    CompatibilityPolicy,
    FeedHoldReason,
    File,
    FileType,
    MaterialSource,
    Model,
    Printer,
    PrinterPermission,
    PrinterProvider,
    PrinterRole,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    RoutingStrategy,
)
from app.db.session import get_session_factory
from app.modules.printing import (
    dispatch_leases,
    materials,
    printer_jobs,
    spool_reservations,
)
from app.modules.printing.dispatch_leases import DispatchAttempt
from app.modules.printing.printer_jobs import (
    DispatchOutcomeUnknownError,
    PrinterJobError,
    transfer_artifact,
)
from app.modules.printing.printer_provider import (
    PrinterProviderClient,
    ProviderCapabilities,
    ProviderError,
    capabilities_for_provider,
)
from app.modules.storage import artifact_content
from app.modules.storage.capacity import CapacityManager
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    a_gcode_artifact,
    build_material_slot,
    build_model,
    build_print_job,
    build_printer,
    detached_file,
    printer_config,
    user_config,
)
from tests.factories.printable import build_free_printer, build_printable
from tests.fixtures.three_mf_projects import build_sliced_project


def _provider_builder(provider: PrinterProviderClient):
    return lambda _printer: provider


_HAS_NOT_PRINTED = LastRun(state="standby", filename=None, history_empty=True)


def _unused_provider_builder(_printer: Printer) -> PrinterProviderClient:
    raise AssertionError("provider construction should not be reached")


# ---------------------------------------------------------------------------
# transfer_artifact
# ---------------------------------------------------------------------------

_WAIT_SECONDS = 10
_NAS_GCODE = b"G28\n; from NAS\n"


class _LoopOnly:
    """A blocking read that only a running event loop can let finish."""

    def __init__(self) -> None:
        self.reading = threading.Event()
        self.answered = threading.Event()

    def read(self) -> None:
        self.reading.set()
        if not self.answered.wait(_WAIT_SECONDS):
            raise AssertionError("the event loop stopped while the file was read")

    async def until_reading(self) -> None:
        async with asyncio.timeout(_WAIT_SECONDS):
            while not self.reading.is_set():
                await asyncio.sleep(0.001)

    async def answer(self) -> None:
        await self.until_reading()
        self.answered.set()


class _ScratchWatcher:
    """A printer that records which temporary copies exist while it receives."""

    capabilities = ProviderCapabilities(
        supported=frozenset({Capability.UPLOAD}),
        accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
    )

    def __init__(self, scratch: Path, *, failure: Exception | None = None) -> None:
        self.scratch = scratch
        self.failure = failure
        self.hold = asyncio.Event()
        self.hold.set()
        self.receiving = asyncio.Event()
        self.copies: list[bytes] = []
        self.received: list[Path] = []

    async def upload(self, local: Path, _remote: str) -> None:
        self.received.append(local)
        self.copies = [path.read_bytes() for path in self.scratch.iterdir()]
        self.receiving.set()
        await self.hold.wait()
        if self.failure is not None:
            raise self.failure


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "scratch"
    directory.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(directory))
    return directory


@pytest.fixture
def nas_artifact(tmp_path: Path) -> File:
    source = tmp_path / "nas" / "external.gcode"
    source.parent.mkdir()
    source.write_bytes(_NAS_GCODE)
    return detached_file(
        id=1,
        path=str(source),
        original_filename=source.name,
        file_type=FileType.GCODE,
        size_bytes=len(_NAS_GCODE),
        sha256=hashlib.sha256(_NAS_GCODE).hexdigest(),
        is_external=True,
    )


def _held_space() -> list[str]:
    return list(CapacityManager(get_session_factory()).transient_claims())


# ---------------------------------------------------------------------------
# _dispatch_claimed guard clauses
# ---------------------------------------------------------------------------


def _seeded_upload_job(db_session: Session) -> tuple[Printer, PrintJob]:
    printer = build_printer(
        db_session,
        name="Capabilities",
        moonraker_url="http://caps",
        status=PrinterStatus.READY,
    )
    artifact = a_gcode_artifact(db_session, "Queue cube")
    job = build_print_job(
        db_session,
        artifact,
        printer_id=printer.id,
        remote_filename="x.gcode",
        state=PrintJobState.UPLOADING,
    )
    return printer, job


# ---------------------------------------------------------------------------
# run_fleet_scheduler tick loop
# ---------------------------------------------------------------------------


class TestProjectSubtaskId:
    """New project attempts never reuse an identity a printer already reported."""

    def test_rejects_stored_subtask_candidates(self, db_session, monkeypatch):
        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
        artifact = a_gcode_artifact(db_session)
        build_print_job(
            db_session,
            artifact,
            printer=printer,
            provider_job_id="2147483647",
            external_subtask_id="2147483646",
        )
        build_print_job(db_session, artifact, printer=printer, provider_job_id="42")
        proposed = iter([2147483645, 41, 104])
        limits = []

        def next_candidate(limit):
            limits.append(limit)
            return next(proposed)

        monkeypatch.setattr(dispatch_leases.secrets, "randbelow", next_candidate)
        assert dispatch_leases.project_subtask_id(db_session, printer.id) == "105"
        assert limits == [2147483646] * 3


class TestTransferArtifact:
    @pytest.mark.asyncio
    async def test_refuses_a_native_project_before_upload_to_a_toolpath_only_client(
        self, local_storage: Path
    ) -> None:
        backend = LocalStorageBackend()
        artifact = detached_file(
            id=1,
            path=str(local_storage / "files" / "native.gcode.3mf"),
            original_filename="native.gcode.3mf",
            file_type=FileType.GCODE,
        )
        backend.write_bytes(build_sliced_project(), artifact.path)
        provider = AsyncMock(spec=PrinterProviderClient)
        provider.capabilities = ProviderCapabilities(
            supported=frozenset({Capability.START, Capability.UPLOAD}),
            accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
        )

        with pytest.raises(PrinterJobError, match="artifact_format_not_supported"):
            await transfer_artifact(
                backend,
                provider,
                artifact,
                "native.gcode.3mf",
                start_print=True,
                plate_index=2,
                subtask_id="1",
            )

        provider.upload.assert_not_awaited()
        provider.start.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_keeps_the_event_loop_running_while_storage_delivers_the_file(
        self, tmp_path: Path
    ) -> None:
        store = _LoopOnly()

        class Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                store.read()
                target = tmp_path / "x.gcode"
                target.write_bytes(b"G28\n")
                yield target

        artifact = detached_file(
            path="vault-data/x.gcode",
            original_filename="x.gcode",
            file_type=FileType.GCODE,
        )
        provider = _ScratchWatcher(tmp_path)

        await asyncio.gather(
            transfer_artifact(
                Backend(), provider, artifact, "x.gcode", start_print=False
            ),
            store.answer(),
        )

        assert provider.copies == [b"G28\n"]

    @pytest.mark.asyncio
    async def test_keeps_the_event_loop_running_while_a_plate_is_unpacked(
        self, local_storage: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = LocalStorageBackend()
        artifact = detached_file(
            path=str(local_storage / "files" / "plates.gcode.3mf"),
            original_filename="plates.gcode.3mf",
            file_type=FileType.GCODE,
        )
        backend.write_bytes(build_sliced_project(), artifact.path)
        archive = _LoopOnly()
        unpack = printer_jobs.plate_toolpath

        @contextmanager
        def slow_unpack(source: Path, plate_index: int):
            archive.read()
            with unpack(source, plate_index) as toolpath:
                yield toolpath

        monkeypatch.setattr(printer_jobs, "plate_toolpath", slow_unpack)
        provider = _ScratchWatcher(local_storage / "files")

        await asyncio.gather(
            transfer_artifact(
                backend,
                provider,
                artifact,
                "plate.gcode",
                start_print=False,
                plate_index=2,
            ),
            archive.answer(),
        )

        (sent,) = provider.received
        assert (sent.suffix, sent.exists()) == (".gcode", False)

    @pytest.mark.asyncio
    async def test_sends_a_locally_stored_file_without_a_copy(
        self, local_storage: Path, scratch: Path
    ) -> None:
        backend = LocalStorageBackend()
        stored = local_storage / "files" / "stored.gcode"
        backend.write_bytes(b"G28\n", str(stored))
        artifact = detached_file(
            path=str(stored),
            original_filename="stored.gcode",
            file_type=FileType.GCODE,
        )
        provider = _ScratchWatcher(scratch)

        await transfer_artifact(
            backend, provider, artifact, "stored.gcode", start_print=False
        )

        assert (provider.received, provider.copies) == ([stored], [])

    @pytest.mark.asyncio
    async def test_removes_the_temporary_copy_after_a_send(
        self, scratch: Path, nas_artifact: File
    ) -> None:
        provider = _ScratchWatcher(scratch)

        await transfer_artifact(
            get_backend(), provider, nas_artifact, "external.gcode", start_print=False
        )

        assert provider.copies == [_NAS_GCODE]
        assert (list(scratch.iterdir()), _held_space()) == ([], [])

    @pytest.mark.asyncio
    async def test_removes_the_temporary_copy_after_a_refused_upload(
        self, scratch: Path, nas_artifact: File
    ) -> None:
        refusal = ProviderError("printer is full", code="provider_rejected")
        provider = _ScratchWatcher(scratch, failure=refusal)

        with pytest.raises(ProviderError) as raised:
            await transfer_artifact(
                get_backend(),
                provider,
                nas_artifact,
                "external.gcode",
                start_print=False,
            )

        assert raised.value is refusal
        assert provider.copies == [_NAS_GCODE]
        assert (list(scratch.iterdir()), _held_space()) == ([], [])

    @pytest.mark.asyncio
    async def test_removes_the_temporary_copy_after_cancellation_while_copying(
        self,
        scratch: Path,
        nas_artifact: File,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        nas = _LoopOnly()
        monkeypatch.setattr(artifact_content, "checkpoint", nas.read)
        provider = _ScratchWatcher(scratch)
        sending = asyncio.create_task(
            transfer_artifact(
                get_backend(),
                provider,
                nas_artifact,
                "external.gcode",
                start_print=False,
            )
        )
        await nas.until_reading()

        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending
        copies_when_told = len(list(scratch.iterdir()))
        nas.answered.set()
        await asyncio.get_running_loop().shutdown_default_executor()

        assert (copies_when_told, provider.received) == (1, [])
        assert (list(scratch.iterdir()), _held_space()) == ([], [])

    @pytest.mark.asyncio
    async def test_removes_the_temporary_copy_after_cancellation_while_uploading(
        self, scratch: Path, nas_artifact: File
    ) -> None:
        provider = _ScratchWatcher(scratch)
        provider.hold.clear()
        sending = asyncio.create_task(
            transfer_artifact(
                get_backend(),
                provider,
                nas_artifact,
                "external.gcode",
                start_print=False,
            )
        )
        await provider.receiving.wait()

        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending

        assert provider.copies == [_NAS_GCODE]
        assert (list(scratch.iterdir()), _held_space()) == ([], [])

    @pytest.mark.asyncio
    async def test_reports_an_external_file_that_changed_as_a_storage_error(
        self, scratch: Path, nas_artifact: File
    ) -> None:
        Path(nas_artifact.path).write_bytes(_NAS_GCODE.replace(b"NAS", b"SAN"))
        provider = _ScratchWatcher(scratch)

        with pytest.raises(PrinterJobError, match="storage_error") as raised:
            await transfer_artifact(
                get_backend(),
                provider,
                nas_artifact,
                "external.gcode",
                start_print=False,
            )

        assert isinstance(
            raised.value.__cause__, artifact_content.ArtifactContentChangedError
        )
        assert (provider.received, list(scratch.iterdir())) == ([], [])

    def test_transfer_artifact_wraps_download_failure_as_storage_error(
        self,
        tmp_path: Path,
    ) -> None:
        class Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                raise OSError("disk full")
                yield tmp_path / "unreachable.gcode"

        backend = Backend()
        artifact = detached_file(
            id=1,
            path="vault-data/x.gcode",
            original_filename="x.gcode",
            file_type=FileType.GCODE,
            sha256="a" * 64,
        )

        async def _run() -> None:
            with pytest.raises(PrinterJobError, match="storage_error"):
                await transfer_artifact(
                    backend, AsyncMock(), artifact, "x.gcode", start_print=True
                )

        asyncio.run(_run())

    def test_transfer_artifact_raises_when_blob_missing(self) -> None:
        backend = AsyncMock()
        backend.exists = lambda _key: False
        artifact = detached_file(
            id=1,
            path="vault-data/gone.gcode",
            original_filename="gone.gcode",
            file_type=FileType.GCODE,
            sha256="a" * 64,
        )

        async def _run() -> None:
            with pytest.raises(PrinterJobError, match="file_blob_missing"):
                await transfer_artifact(
                    backend, AsyncMock(), artifact, "gone.gcode", start_print=True
                )

        asyncio.run(_run())

    def test_transfer_artifact_reports_an_upload_timeout_as_a_definite_failure(
        self,
        tmp_path: Path,
    ) -> None:
        class Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                target = tmp_path / "x.gcode"
                target.write_bytes(b"G28\n")
                yield target

        artifact = detached_file(
            id=1,
            path="vault-data/x.gcode",
            original_filename="x.gcode",
            file_type=FileType.GCODE,
            sha256="a" * 64,
        )
        provider = AsyncMock()
        provider.capabilities = ProviderCapabilities(
            supported=frozenset({Capability.START, Capability.UPLOAD}),
            accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
        )
        provider.upload.side_effect = ProviderError(
            "timed out", code="provider_timeout"
        )

        async def _run() -> None:
            # The start command is never sent after a failed upload, so a
            # retry cannot duplicate a print.
            with pytest.raises(ProviderError) as raised:
                await transfer_artifact(
                    provider=provider,
                    backend=Backend(),
                    artifact=artifact,
                    remote_filename="x.gcode",
                    start_print=True,
                    mark_outcome_unknown=True,
                )
            assert raised.value.code == "provider_timeout"
            assert not isinstance(raised.value, DispatchOutcomeUnknownError)
            provider.start.assert_not_called()

        asyncio.run(_run())

    def test_transfer_artifact_marks_a_start_the_provider_cannot_confirm_as_unknown(
        self,
        tmp_path: Path,
    ) -> None:
        class Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                target = tmp_path / "x.gcode"
                target.write_bytes(b"G28\n")
                yield target

        artifact = detached_file(
            id=1,
            path="vault-data/x.gcode",
            original_filename="x.gcode",
            file_type=FileType.GCODE,
            sha256="a" * 64,
        )
        provider = AsyncMock()
        provider.capabilities = ProviderCapabilities(
            supported=frozenset({Capability.START, Capability.UPLOAD}),
            accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
        )
        provider.last_run = AsyncMock(return_value=_HAS_NOT_PRINTED)
        provider.start.side_effect = ProviderError(
            "dispatch_outcome_unknown", code="dispatch_outcome_unknown"
        )

        async def _run() -> None:
            with pytest.raises(DispatchOutcomeUnknownError):
                await transfer_artifact(
                    provider=provider,
                    backend=Backend(),
                    artifact=artifact,
                    remote_filename="x.gcode",
                    start_print=True,
                    mark_outcome_unknown=True,
                )

        asyncio.run(_run())

    def test_transfer_artifact_reads_an_external_source_without_the_vault_backend(
        self, tmp_path: Path
    ) -> None:
        payload = b"G28\n; from NAS\n"
        source = tmp_path / "nas" / "external.gcode"
        source.parent.mkdir()
        source.write_bytes(payload)
        artifact = detached_file(
            id=1,
            path=str(source),
            original_filename=source.name,
            file_type=FileType.GCODE,
            size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            is_external=True,
        )

        class VaultBackend:
            def exists(self, _key: str) -> bool:
                raise AssertionError("external path reached the active vault backend")

        uploaded: list[bytes] = []

        class Provider:
            capabilities = ProviderCapabilities(
                supported=frozenset({Capability.START, Capability.UPLOAD}),
                accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
            )

            async def upload(self, local: Path, _remote: str) -> None:
                uploaded.append(local.read_bytes())

            async def last_run(self) -> LastRun:
                return _HAS_NOT_PRINTED

            async def start(self, _remote: str) -> None:
                return None

        asyncio.run(
            transfer_artifact(
                VaultBackend(),
                Provider(),
                artifact,
                "external.gcode",
                start_print=True,
            )
        )

        assert uploaded == [payload]

    def test_invalid_bgcode_is_rejected_before_provider_io(
        self, tmp_path: Path
    ) -> None:
        class Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                target = tmp_path / "broken.bgcode"
                target.write_bytes(b"GCDE-broken")
                yield target

        artifact = detached_file(
            id=1,
            path="vault-data/broken.bgcode",
            original_filename="broken.bgcode",
            file_type=FileType.GCODE,
        )
        provider = AsyncMock()
        provider.capabilities = ProviderCapabilities(
            supported=frozenset({Capability.START, Capability.UPLOAD}),
            accepted_print_formats=frozenset({PrintArtifactFormat.BGCODE_BINARY}),
        )

        with pytest.raises(PrinterJobError, match="invalid_binary_gcode"):
            asyncio.run(
                transfer_artifact(
                    Backend(), provider, artifact, "broken.bgcode", start_print=False
                )
            )

        provider.upload.assert_not_awaited()

    def test_valid_bgcode_reaches_a_compatible_provider(self, tmp_path: Path) -> None:
        body = b"G1 X1\n"
        payload = (
            b"GCDE"
            + struct.pack("<IH", 1, 0)
            + struct.pack("<HHI", 1, 0, len(body))
            + struct.pack("<H", 2)
            + body
        )

        class Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                target = tmp_path / "valid.bgcode"
                target.write_bytes(payload)
                yield target

        artifact = detached_file(
            id=1,
            path="vault-data/valid.bgcode",
            original_filename="valid.bgcode",
            file_type=FileType.GCODE,
        )
        provider = AsyncMock()
        provider.capabilities = ProviderCapabilities(
            supported=frozenset({Capability.START, Capability.UPLOAD}),
            accepted_print_formats=frozenset({PrintArtifactFormat.BGCODE_BINARY}),
        )

        asyncio.run(
            transfer_artifact(
                Backend(), provider, artifact, "valid.bgcode", start_print=False
            )
        )

        provider.upload.assert_awaited_once()
        provider.start.assert_not_awaited()


class TestReconcileStrandedDispatches:
    def test_stale_immediate_attempt_retains_the_dispatch_lease(self, db_session):
        from datetime import timedelta

        from app.core.time import utcnow
        from app.db.models import PrinterDispatchLease, PrintJobState

        printer = build_printer(db_session, provider=PrinterProvider.BAMBU_LAN)
        artifact = a_gcode_artifact(db_session)
        job = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.UPLOADING
        )
        assert dispatch_leases.acquire(db_session, printer.id, job.id)
        lease = db_session.get(PrinterDispatchLease, printer.id)
        lease.acquired_at = utcnow() - timedelta(minutes=31)
        db_session.commit()

        assert printer_jobs.reconcile_stranded_dispatches() == 1
        db_session.refresh(job)
        assert job.error == "dispatch_outcome_unknown"
        assert job.state == PrintJobState.FAILED
        assert job.retryable is False
        assert db_session.get(PrinterDispatchLease, printer.id).job_id == job.id


class TestDispatchClaimed:
    def test_dispatch_claimed_raises_when_the_printer_row_cannot_be_loaded(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The `queue_dependency_missing` guard, which a correct schema makes
        unreachable.

        This used to hard-delete the printer out from under a queued job. That is
        refused now — `print_jobs.printer_id` is a RESTRICT foreign key and the suite
        enforces foreign keys, as production does — and refusing it is right: the
        state is not reachable through any code path. The guard still earns its
        keep, because an installation upgraded from an older release is missing
        several of those constraints (see
        `tests/integration/db/migrations/test_models_versus_chain.py`), so on that
        schema the row really can vanish.

        Making the lookup return `None` is therefore the honest way to reach it:
        the behaviour under test is how dispatch reacts to a dependency it cannot
        load, not the database's ability to lose one.
        """
        printer = build_printer(
            db_session,
            name="Vanishing",
            moonraker_url="http://vanish",
            status=PrinterStatus.READY,
        )
        artifact = a_gcode_artifact(db_session, "Queue cube")
        job = build_print_job(
            db_session,
            artifact,
            printer_id=printer.id,
            remote_filename="x.gcode",
            state=PrintJobState.UPLOADING,
        )
        real_get = Session.get

        def get(self, entity, ident, *args, **kwargs):
            if entity is Printer:
                return None
            return real_get(self, entity, ident, *args, **kwargs)

        monkeypatch.setattr(Session, "get", get)

        with pytest.raises(RuntimeError, match="queue_dependency_missing"):
            asyncio.run(
                printer_jobs._dispatch_claimed(
                    DispatchAttempt.of(job), _unused_provider_builder
                )
            )  # noqa: SLF001

    def test_dispatch_claimed_raises_when_job_has_no_printer(
        self, db_session: Session
    ) -> None:
        artifact = a_gcode_artifact(db_session, "Queue cube")
        job = build_print_job(
            db_session,
            artifact,
            printer_id=None,
            remote_filename="x.gcode",
            state=PrintJobState.UPLOADING,
        )

        with pytest.raises(RuntimeError, match="queue_job_not_found"):
            asyncio.run(
                printer_jobs._dispatch_claimed(
                    DispatchAttempt.of(job), _unused_provider_builder
                )
            )  # noqa: SLF001

    def test_dispatch_claimed_raises_when_provider_cannot_upload_or_start(
        self,
        db_session: Session,
    ) -> None:
        _printer, job = _seeded_upload_job(db_session)
        provider = AsyncMock()
        provider.capabilities = ProviderCapabilities(
            supported=frozenset()
        )  # no START/UPLOAD

        with pytest.raises(ProviderError, match="operation_not_supported_for_provider"):
            asyncio.run(
                printer_jobs._dispatch_claimed(
                    DispatchAttempt.of(job), _provider_builder(provider)
                )
            )  # noqa: SLF001

    def test_dispatch_claimed_refuses_a_printer_that_is_printing(
        self,
        db_session: Session,
    ) -> None:
        _printer, job = _seeded_upload_job(db_session)
        provider = AsyncMock()
        from app.modules.printing.printer_provider import Capability

        provider.capabilities = ProviderCapabilities(
            supported=frozenset({Capability.START, Capability.UPLOAD}),
            accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
            requires_ready_before_send=True,
        )
        provider.query_status.return_value = {
            "result": {"status": {"print_stats": {"state": "printing"}}}
        }

        with pytest.raises(ProviderError, match="printer_busy"):
            asyncio.run(
                printer_jobs._dispatch_claimed(
                    DispatchAttempt.of(job), _provider_builder(provider)
                )
            )  # noqa: SLF001

    def test_dispatch_claimed_proceeds_when_ready_before_send_reports_idle(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        _printer, job = _seeded_upload_job(db_session)
        provider = AsyncMock()
        from app.modules.printing.printer_provider import Capability

        provider.capabilities = ProviderCapabilities(
            supported=frozenset({Capability.START, Capability.UPLOAD}),
            accepted_print_formats=frozenset({PrintArtifactFormat.GCODE_TEXT}),
            requires_ready_before_send=True,
        )
        provider.query_status.return_value = {
            "result": {"status": {"print_stats": {"state": "idle"}}}
        }

        class _Backend:
            def exists(self, _key: str) -> bool:
                return True

            @contextmanager
            def local_path(self, _key: str):
                target = tmp_path / "dispatch-artifact.gcode"
                target.write_text("G28\n")
                yield target

        with (
            patch(
                "app.modules.printing.printer_jobs.get_backend", return_value=_Backend()
            ),
        ):
            asyncio.run(
                printer_jobs._dispatch_claimed(
                    DispatchAttempt.of(job), _provider_builder(provider)
                )
            )  # noqa: SLF001

        provider.upload.assert_awaited_once()
        provider.start.assert_awaited_once()


class TestDrainDispatchQueue:
    """One ``printing.dispatch`` slice: dispatch until nothing is eligible."""

    def test_dispatches_until_nothing_is_eligible(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        queue = [41, 42, None]

        async def fake_dispatch_next(
            _provider_builder, *, deadline=None, refused=None
        ) -> int | None:
            return queue.pop(0)

        monkeypatch.setattr(printer_jobs, "dispatch_next", fake_dispatch_next)
        printer_jobs.scheduler_status.last_dispatch_at = None

        dispatched = asyncio.run(
            printer_jobs.drain_dispatch_queue(
                _unused_provider_builder, budget_seconds=5
            )
        )

        assert dispatched == 2
        assert queue == []
        assert printer_jobs.scheduler_status.last_dispatch_at is not None

    def test_a_bad_claim_ends_the_slice(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # The next slice starts from the database again; a failing claim must
        # not spin inside this one.
        calls: list[int] = []

        async def failing_dispatch_next(
            _provider_builder, *, deadline=None, refused=None
        ) -> int | None:
            calls.append(1)
            raise RuntimeError("simulated tick failure")

        monkeypatch.setattr(printer_jobs, "dispatch_next", failing_dispatch_next)
        printer_jobs.scheduler_status.last_error = None

        dispatched = asyncio.run(
            printer_jobs.drain_dispatch_queue(
                _unused_provider_builder, budget_seconds=5
            )
        )

        assert (dispatched, len(calls)) == (0, 1)
        assert printer_jobs.scheduler_status.last_error == "RuntimeError"

    def test_a_successful_claim_clears_the_last_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def nothing_queued(
            _provider_builder, *, deadline=None, refused=None
        ) -> int | None:
            return None

        monkeypatch.setattr(printer_jobs, "dispatch_next", nothing_queued)
        printer_jobs.scheduler_status.last_error = "RuntimeError"

        asyncio.run(
            printer_jobs.drain_dispatch_queue(
                _unused_provider_builder, budget_seconds=5
            )
        )

        assert printer_jobs.scheduler_status.last_error is None

    def test_stops_when_the_slice_budget_is_spent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A slice returns so the lane can run other Jobs; a queue that never
        # empties is continued by the next slice, not by this one.
        async def always_one(
            _provider_builder, *, deadline=None, refused=None
        ) -> int | None:
            await asyncio.sleep(0.01)
            return 7

        monkeypatch.setattr(printer_jobs, "dispatch_next", always_one)

        dispatched = asyncio.run(
            printer_jobs.drain_dispatch_queue(
                _unused_provider_builder, budget_seconds=0.05
            )
        )

        assert 1 <= dispatched < 50


class TestPrinter:
    def test_dispatch_rechecks_printer_grant_after_enqueue(
        self, db_session: Session
    ) -> None:
        printer = printer_config(
            "Revoked", moonraker_url="http://revoked", status=PrinterStatus.READY
        )
        user = user_config("revoked-user")
        db_session.add_all([printer, user])
        db_session.commit()
        db_session.refresh(printer)
        db_session.refresh(user)
        artifact = a_gcode_artifact(db_session, "revoked-cube")
        permission = PrinterPermission(
            printer_id=printer.id, user_id=user.id, role=PrinterRole.PRINT
        )
        db_session.add(permission)
        db_session.commit()
        job = build_print_job(
            db_session,
            artifact,
            printer_id=printer.id,
            remote_filename="revoked.gcode",
            state=PrintJobState.QUEUED,
            routing_strategy=RoutingStrategy.MANUAL,
            requested_by=user.id,
        )
        db_session.delete(permission)
        db_session.commit()

        assert asyncio.run(printer_jobs.dispatch_next(_unused_provider_builder)) is None
        db_session.refresh(job)
        assert job.state == PrintJobState.QUEUED
        assert job.blocked_reason == "printer_access_revoked"


@pytest.fixture
def member_queue(
    db_session: Session,
    make_user,
    make_printer,
    make_collection,
    grant_role,
    grant_printer_role,
):
    """Queue one member's job, with every grant dispatch needs unless withheld."""

    def queue(*, printer_role=PrinterRole.PRINT, collection_role=CollectionRole.EDIT):
        member = make_user()
        printer = make_printer()
        folder = make_collection(f"Folder {member.id}")
        artifact = a_gcode_artifact(db_session, collection=folder)
        get_backend().write_bytes(b"G28\n", artifact.path)
        if printer_role is not None:
            grant_printer_role(member, printer, printer_role)
        if collection_role is not None:
            grant_role(member, folder, collection_role)
        job = build_print_job(
            db_session, artifact, printer=printer, requested_by=member.id
        )
        return job, member

    return queue


class TestDispatchNext:
    """Grants are read again when a job is selected, not trusted from its enqueue."""

    @staticmethod
    def _accepting_provider() -> AsyncMock:
        provider = AsyncMock(spec=PrinterProviderClient)
        provider.capabilities = capabilities_for_provider(PrinterProvider.MOONRAKER)
        provider.last_run = AsyncMock(return_value=_HAS_NOT_PRINTED)
        return provider

    def test_member_holding_both_grants_prints(
        self, db_session: Session, member_queue
    ) -> None:
        job, _ = member_queue()
        provider = self._accepting_provider()

        dispatched = asyncio.run(
            printer_jobs.dispatch_next(_provider_builder(provider))
        )

        assert dispatched == job.id
        db_session.refresh(job)
        assert job.state is PrintJobState.STARTED
        provider.start.assert_awaited_once_with(job.remote_filename)

    @pytest.mark.parametrize(
        ("grants", "reason"),
        [
            pytest.param(
                {"printer_role": None}, "printer_access_revoked", id="no-printer-grant"
            ),
            pytest.param(
                {"printer_role": PrinterRole.VIEW},
                "printer_access_revoked",
                id="view-only-printer",
            ),
            pytest.param(
                {"collection_role": None},
                "collection_access_revoked",
                id="no-collection-grant",
            ),
            pytest.param(
                {"collection_role": CollectionRole.VIEW},
                "collection_access_revoked",
                id="view-only-collection",
            ),
        ],
    )
    def test_missing_grant_blocks_the_job(
        self, db_session: Session, member_queue, grants, reason
    ) -> None:
        job, _ = member_queue(**grants)

        assert asyncio.run(printer_jobs.dispatch_next(_unused_provider_builder)) is None

        db_session.refresh(job)
        assert job.state is PrintJobState.QUEUED
        assert job.blocked_reason == reason

    def test_disabled_requester_blocks_the_job(
        self, db_session: Session, member_queue
    ) -> None:
        job, member = member_queue()
        member.is_active = False
        db_session.commit()

        assert asyncio.run(printer_jobs.dispatch_next(_unused_provider_builder)) is None

        db_session.refresh(job)
        assert job.state is PrintJobState.QUEUED
        assert job.blocked_reason == "requester_access_revoked"

    def test_model_outside_any_collection_blocks_a_member(
        self, db_session: Session, member_queue
    ) -> None:
        job, _ = member_queue()
        db_session.get_one(Model, job.model_id).collection_id = None
        db_session.commit()

        assert asyncio.run(printer_jobs.dispatch_next(_unused_provider_builder)) is None

        db_session.refresh(job)
        assert job.blocked_reason == "collection_access_revoked"

    def test_a_file_whose_machine_joins_the_fleet_later_asks_again(
        self, db_session: Session
    ) -> None:
        """Nobody accepted it: the name meant nothing here when it was queued."""
        mk4 = build_free_printer(db_session)
        file = build_printable(db_session, build_model(db_session), machine="Voron 2.4")
        job = build_print_job(
            db_session,
            file,
            printer=mk4,
            compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
        )
        build_free_printer(db_session, "Voron", machine="Voron 2.4")

        assert asyncio.run(printer_jobs.dispatch_next(_unused_provider_builder)) is None

        db_session.refresh(job)
        assert (job.state, job.blocked_reason) == (
            PrintJobState.QUEUED,
            "material_mismatch_confirmation_required",
        )

    @pytest.mark.parametrize("profile", [None, "MINI"])
    def test_an_accepted_machine_prints_until_the_printer_is_another(
        self, db_session: Session, profile: str | None
    ) -> None:
        mk4 = build_free_printer(db_session)
        build_free_printer(db_session, "Voron", machine="Voron 2.4")
        file = build_printable(
            db_session,
            build_model(db_session),
            machine="Voron 2.4",
            revision_number=1,
        )
        get_backend().write_bytes(b"G28\n", file.path)
        evidence = materials.compatibility_for_printer(
            db_session, file.id, mk4.id
        ).compatibility_confirmation
        job = build_print_job(
            db_session,
            file,
            printer=mk4,
            compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
        )
        spool_reservations.set_compatibility_confirmation(db_session, job, evidence)
        if profile is not None:
            mk4.model_name = profile
        db_session.commit()

        dispatched = asyncio.run(
            printer_jobs.dispatch_next(_provider_builder(self._accepting_provider()))
        )

        db_session.refresh(job)
        assert (dispatched, job.blocked_reason) == (
            (job.id, None)
            if profile is None
            else (None, "material_mismatch_confirmation_required")
        )

    @pytest.mark.parametrize(
        ("filaments", "hold"),
        [
            pytest.param(("PLA",), None, id="one"),
            pytest.param(("PLA", "PETG"), FeedHoldReason.UNSUPPORTED, id="several"),
            pytest.param((), FeedHoldReason.STATE_UNKNOWN, id="not-recorded"),
        ],
    )
    def test_a_printer_with_a_cfs_starts_one_filament_only(
        self, db_session: Session, filaments, hold
    ) -> None:
        printer = build_printer(db_session)
        for letter, material in (("A", "PLA"), ("B", "PETG")):
            build_material_slot(
                db_session,
                printer,
                slot_key=f"creality_cfs:1:{letter}",
                source=MaterialSource.CREALITY_CFS,
                material_type=material,
            )
        file = build_printable(
            db_session,
            build_model(db_session),
            machine=None,
            materials=filaments,
            revision_number=1,
        )
        get_backend().write_bytes(b"G28\n", file.path)
        job = build_print_job(db_session, file, printer=printer)
        provider = self._accepting_provider()

        asyncio.run(printer_jobs.dispatch_next(_provider_builder(provider)))

        db_session.refresh(job)
        assert job.hold_reason is hold
        assert provider.start.await_count == (1 if hold is None else 0)

    def test_blocked_job_yields_to_another_members_job(
        self, db_session: Session, member_queue
    ) -> None:
        """Both jobs share one batch, so each must be judged by its own grants."""
        blocked, _ = member_queue(printer_role=None)
        runnable, _ = member_queue()

        dispatched = asyncio.run(
            printer_jobs.dispatch_next(_provider_builder(self._accepting_provider()))
        )

        assert dispatched == runnable.id
        db_session.refresh(blocked)
        assert blocked.state is PrintJobState.QUEUED
        assert blocked.blocked_reason == "printer_access_revoked"
