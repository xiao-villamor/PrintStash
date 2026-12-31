"""Request admission preserves maintenance and releases cancelled read generations."""

import asyncio
import json
from threading import Event
from unittest.mock import AsyncMock, Mock

import pytest

from app.api.vault_generation import VaultGenerationMiddleware
from app.modules.storage.storage_backend import generations
from app.modules.storage.storage_backend.runtime import StorageBackendNotBound
from app.runtime import maintenance
from app.runtime.maintenance import end_restore_maintenance, hold_restore_maintenance


class TestVaultGenerationMiddleware:
    @pytest.mark.asyncio
    async def test_prioritizes_the_complete_mutating_request(self, db_session):
        observed = []

        async def application(scope, receive, send):
            observed.append(maintenance.foreground_mutations_pending())
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})
            await asyncio.sleep(0)
            observed.append(maintenance.foreground_mutations_pending())

        await VaultGenerationMiddleware(application)(
            {"type": "http", "path": "/api/v1/ingest/orca", "method": "POST"},
            AsyncMock(),
            AsyncMock(),
        )
        assert observed == [True, True]
        assert not maintenance.foreground_mutations_pending()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
    async def test_clears_priority_after_request_failure(self, db_session, failure):
        async def application(scope, receive, send):
            assert maintenance.foreground_mutations_pending()
            raise failure()

        with pytest.raises(failure):
            await VaultGenerationMiddleware(application)(
                {"type": "http", "path": "/api/v1/models", "method": "POST"},
                AsyncMock(),
                AsyncMock(),
            )
        assert not maintenance.foreground_mutations_pending()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
    async def test_leaves_read_requests_outside_mutation_priority(
        self, db_session, method
    ):
        observed = []

        async def application(scope, receive, send):
            observed.append(maintenance.foreground_mutations_pending())

        await VaultGenerationMiddleware(application)(
            {"type": "http", "path": "/api/v1/models", "method": method},
            AsyncMock(),
            AsyncMock(),
        )
        assert observed == [False]
        assert not maintenance.foreground_mutations_pending()

    @pytest.mark.asyncio
    async def test_migration_mutations_are_refused_during_recovery(self):
        application, receive, send = AsyncMock(), AsyncMock(), AsyncMock()
        hold_restore_maintenance()
        try:
            await VaultGenerationMiddleware(application)(
                {
                    "type": "http",
                    "path": "/api/v1/storage/migrations/run/pause",
                    "method": "POST",
                },
                receive,
                send,
            )
        finally:
            end_restore_maintenance()
        application.assert_not_awaited()
        headers, body = [call.args[0] for call in send.await_args_list]
        assert headers["status"] == 503
        assert (b"retry-after", b"5") in headers["headers"]
        assert json.loads(body["body"]) == {"detail": "restore_in_progress"}

    @pytest.mark.asyncio
    async def test_cancelled_admission_releases_its_late_generation(
        self, db_session, monkeypatch
    ):
        entered, release, closed = Event(), Event(), Event()
        real_pin, real_close = generations.pin, generations.ReadGeneration.close
        epoch = generations.current_epoch()
        application = AsyncMock()

        def delayed_pin():
            entered.set()
            if not release.wait(2):
                raise TimeoutError("test admission was not released")
            return real_pin()

        def observed_close(lease):
            real_close(lease)
            closed.set()

        monkeypatch.setattr(generations, "pin", delayed_pin)
        monkeypatch.setattr(generations.ReadGeneration, "close", observed_close)
        request = asyncio.create_task(
            VaultGenerationMiddleware(application)(
                {"type": "http", "path": "/api/v1/files/1/download", "method": "GET"},
                AsyncMock(),
                AsyncMock(),
            )
        )
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            release.set()
            assert await asyncio.to_thread(closed.wait, 2)
            assert not generations.has_readers(epoch)
            application.assert_not_awaited()
        finally:
            release.set()
            await asyncio.gather(request, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_serves_the_request_unpinned_before_storage_is_bound(
        self, monkeypatch
    ):
        application = AsyncMock()
        monkeypatch.setattr(
            generations,
            "pin",
            Mock(side_effect=StorageBackendNotBound("storage_backend_not_bound")),
        )
        scope = {"type": "http", "path": "/api/v1/files/1/download", "method": "GET"}
        receive, send = AsyncMock(), AsyncMock()

        await VaultGenerationMiddleware(application)(scope, receive, send)

        application.assert_awaited_once_with(scope, receive, send)

    @pytest.mark.asyncio
    async def test_a_failure_quoting_the_unbound_code_is_not_swallowed(
        self, monkeypatch
    ):
        application = AsyncMock()
        monkeypatch.setattr(
            generations,
            "pin",
            Mock(
                side_effect=RuntimeError("generation lost: storage_backend_not_bound")
            ),
        )
        with pytest.raises(RuntimeError, match="generation lost"):
            await VaultGenerationMiddleware(application)(
                {"type": "http", "path": "/api/v1/files/1/download", "method": "GET"},
                AsyncMock(),
                AsyncMock(),
            )
        application.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unexpected_admission_failure_is_not_swallowed(self, monkeypatch):
        application = AsyncMock()
        monkeypatch.setattr(
            generations, "pin", Mock(side_effect=RuntimeError("broken admission"))
        )
        with pytest.raises(RuntimeError, match="broken admission"):
            await VaultGenerationMiddleware(application)(
                {"type": "http", "path": "/api/v1/files/1/download", "method": "GET"},
                AsyncMock(),
                AsyncMock(),
            )
        application.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancelled_write_releases_late_admission(self, monkeypatch):
        from app.api import vault_generation

        entered, release, closed = Event(), Event(), Event()

        def begin(*, foreground):
            assert foreground
            entered.set()
            assert release.wait(5)
            return True

        def end(*, foreground):
            assert foreground
            closed.set()

        monkeypatch.setattr(vault_generation, "begin_mutating_operation", begin)
        monkeypatch.setattr(vault_generation, "end_mutating_operation", end)
        application = AsyncMock()
        task = asyncio.create_task(
            VaultGenerationMiddleware(application)(
                {"type": "http", "path": "/api/v1/models", "method": "POST"},
                AsyncMock(),
                AsyncMock(),
            )
        )
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()
            assert await asyncio.to_thread(closed.wait, 2)
            application.assert_not_awaited()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)


class TestVaultLease:
    """Requests on a shared vault hold a generation lease around the refresh."""

    @staticmethod
    def _scope(kind: str, refresh) -> dict:
        state = Mock(refresh_vault=refresh)
        return {
            "type": kind,
            "path": "/api/v1/models",
            "method": "GET",
            "app": Mock(state=state),
        }

    @pytest.mark.asyncio
    async def test_reports_a_busy_vault_to_http(self, monkeypatch):
        from app.api import vault_generation

        monkeypatch.setattr(vault_generation, "try_lease", Mock(return_value=None))
        application, send = AsyncMock(), AsyncMock()

        await VaultGenerationMiddleware(application)(
            self._scope("http", Mock()), AsyncMock(), send
        )

        start = send.await_args_list[0].args[0]
        assert start["status"] == 503
        assert (b"retry-after", b"5") in start["headers"]
        application.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_closes_a_websocket_on_a_busy_vault(self, monkeypatch):
        from app.api import vault_generation

        monkeypatch.setattr(vault_generation, "try_lease", Mock(return_value=None))
        application, send = AsyncMock(), AsyncMock()

        await VaultGenerationMiddleware(application)(
            self._scope("websocket", Mock()), AsyncMock(), send
        )

        send.assert_awaited_once_with({"type": "websocket.close", "code": 1013})
        application.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_releases_the_lease_when_refresh_fails(self, monkeypatch):
        from app.api import vault_generation

        handle = Mock()
        monkeypatch.setattr(vault_generation, "try_lease", Mock(return_value=handle))
        application = AsyncMock()

        with pytest.raises(RuntimeError, match="refresh failed"):
            await VaultGenerationMiddleware(application)(
                self._scope("http", Mock(side_effect=RuntimeError("refresh failed"))),
                AsyncMock(),
                AsyncMock(),
            )

        handle.close.assert_called_once_with()
        application.assert_not_awaited()


class TestRestoreAdmission:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "path",
        ["/api/v1/backups/old/restore", "/api/v1/snapshots/exports/verified/restore"],
    )
    async def test_restore_does_not_wait_for_its_own_mutation(self, db_session, path):
        observed = []

        async def application(scope, receive, send):
            observed.append(maintenance.foreground_mutations_pending())

        await VaultGenerationMiddleware(application)(
            {"type": "http", "path": path, "method": "POST"}, AsyncMock(), AsyncMock()
        )
        assert observed == [False]
