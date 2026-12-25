"""Retired compute tickets never consume another member's execution or output."""

import json

import pytest

from app.runtime.compute.broker import Ticket, active_tickets
from app.runtime.compute.protocol import Priority, RenderRequest


@pytest.fixture
def ticket_factory():
    def make_ticket(name, *, deadline=100):
        return Ticket(
            RenderRequest(
                deadline=deadline,
                priority=Priority.BACKGROUND,
                request_id=name,
                payload="",
                recipe="test",
                units=1,
            ),
            received=1,
        )

    return make_ticket


class TestActiveTickets:
    def test_preserves_live_ticket_order(self, ticket_factory):
        first = ticket_factory("first")
        second = ticket_factory("second")

        active = active_tickets([first, second], now=50)

        assert active == [first, second]
        assert first.result is second.result is None
        assert not first.ready.is_set()
        assert not second.ready.is_set()

    def test_retires_only_expired_members(self, ticket_factory):
        expired = ticket_factory("expired", deadline=50)
        live = ticket_factory("live")

        active = active_tickets([expired, live], now=50)

        assert active == [live]
        assert json.loads(expired.result) == {"error": "deadline"}
        assert expired.ready.is_set()
        assert not live.ready.is_set()

    def test_retires_only_cancelled_members(self, ticket_factory):
        cancelled = ticket_factory("cancelled")
        cancelled.cancelled.set()
        live = ticket_factory("live")

        active = active_tickets([cancelled, live], now=50)

        assert active == [live]
        assert json.loads(cancelled.result) == {"error": "cancelled"}
        assert cancelled.ready.is_set()
        assert not live.ready.is_set()

    def test_retires_a_fully_cancelled_group(self, ticket_factory):
        cancelled = ticket_factory("cancelled")
        cancelled.cancelled.set()

        active = active_tickets([cancelled], now=50)

        assert active == []
        assert json.loads(cancelled.result) == {"error": "cancelled"}
        assert cancelled.ready.is_set()

    def test_releases_retired_geometry_before_waking_handler(self):
        import weakref

        import numpy as np

        from app.runtime.compute.protocol import BinaryRenderRequest

        request = BinaryRenderRequest(
            deadline=100,
            priority=Priority.BACKGROUND,
            request_id="cancelled",
            recipe="test",
            units=1,
            geometry_key="0" * 64,
            geometry_bytes=24,
            header="{}",
        )
        request._decoded = (np.zeros(3),)
        retired = weakref.ref(request._decoded[0])
        from threading import Event

        class Completion(Event):
            released = False

            def set(self):
                self.released = retired() is None
                super().set()

        completion = Completion()
        ticket = Ticket(request, received=1, ready=completion)
        ticket.cancelled.set()

        active = active_tickets([ticket], now=50)

        assert active == []
        assert completion.is_set()
        assert completion.released


class TestPrivateOwnerElection:
    def test_refuses_a_compute_root_it_cannot_make_private(self, tmp_path, monkeypatch):
        import os

        from app.runtime.compute.broker import serve

        tmp_path.chmod(0o777)
        monkeypatch.setattr(os, "fchmod", lambda fd, mode: None)
        with pytest.raises(ValueError, match="compute_private_directory_required"):
            serve(tmp_path)

    def test_refuses_a_compute_root_reached_through_a_symlink(self, tmp_path):
        from app.runtime.compute.broker import serve

        (tmp_path / "target").mkdir(mode=0o700)
        (tmp_path / "root").symlink_to(tmp_path / "target", target_is_directory=True)
        with pytest.raises(ValueError, match="compute_private_directory_required"):
            serve(tmp_path / "root")

    def test_restricts_a_root_that_inherited_group_access(
        self, tmp_path, inherited_group_access
    ):
        # The root lives under the data directory, which a TrueNAS NFSv4 ACL
        # makes 0770 on creation (#836).
        import fcntl
        from unittest.mock import Mock

        from app.runtime.compute.broker import serve

        root = tmp_path / "runtime" / "compute"
        root.mkdir(parents=True)
        factory = Mock()
        with (root / "owner.lock").open("a+b") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert serve(root, dispatcher_factory=factory) is None
        assert root.stat().st_mode & 0o777 == 0o700

    def test_preserves_an_existing_elected_owner(self, tmp_path):
        import fcntl
        from unittest.mock import Mock

        from app.runtime.compute.broker import serve

        factory = Mock()
        with (tmp_path / "owner.lock").open("a+b") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert serve(tmp_path, dispatcher_factory=factory) is None
        factory.assert_not_called()

    @pytest.mark.parametrize("stale", [False, True])
    def test_hides_socket_until_listening(self, tmp_path, monkeypatch, stale):
        import socket

        from app.core.config import _overlay
        from app.runtime.compute.broker import serve

        monkeypatch.setitem(_overlay, "compute_mode", "cpu")
        root = tmp_path / "compute"
        if stale:
            root.mkdir(mode=0o700)
            with socket.socket(socket.AF_UNIX) as abandoned:
                abandoned.bind(str(root / "startup.sock"))
        published = []

        def fail_listen(server, backlog):
            published.append((root / "broker.sock").exists())
            raise OSError("listener unavailable")

        monkeypatch.setattr(socket.socket, "listen", fail_listen)
        with pytest.raises(OSError, match="listener unavailable"):
            serve(root)

        assert published == [False]
        assert not list(root.glob("*.sock"))

    def test_preserves_unrelated_file_at_staging_path(self, tmp_path, monkeypatch):
        import errno

        from app.core.config import _overlay
        from app.runtime.compute.broker import serve

        monkeypatch.setitem(_overlay, "compute_mode", "cpu")
        staging = tmp_path / "startup.sock"
        staging.write_bytes(b"unrelated")

        with pytest.raises(OSError) as exc:
            serve(tmp_path)

        assert exc.value.errno == errno.EADDRINUSE
        assert staging.read_bytes() == b"unrelated"
