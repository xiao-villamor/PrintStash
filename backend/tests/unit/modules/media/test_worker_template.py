"""Warm template request limits fail before any worker is forked."""

from io import StringIO
from unittest.mock import Mock

import pytest

from app.modules.media import worker_template as template


class TestTemplateInput:
    @pytest.mark.parametrize("size", [0, template.MAX_REQUEST_BYTES + 1])
    def test_refuses_invalid_request_size(self, size):
        connection = Mock()
        connection.recv.return_value = template.LENGTH.pack(size)
        with pytest.raises(ValueError, match="invalid worker request size"):
            template._request(connection)

    def test_refuses_truncated_request(self):
        connection = Mock()
        connection.recv.side_effect = [b"x", b""]
        with pytest.raises(ValueError, match="worker request ended early"):
            template._request(connection)

    @pytest.mark.parametrize("found", [False, True])
    def test_requires_virtual_size_evidence(self, monkeypatch, found):
        import builtins

        monkeypatch.setattr(
            builtins,
            "open",
            lambda *args: StringIO(
                "Name: worker\n" + ("VmSize: 123 kB\n" if found else "")
            ),
        )
        if found:
            assert template._virtual_size() == 123 * 1024
        else:
            with pytest.raises(RuntimeError, match="cannot read its virtual size"):
                template._virtual_size()

    def test_forwards_the_explicit_control_descriptor(self, monkeypatch):
        serve = Mock(return_value=7)
        monkeypatch.setattr(template, "serve", serve)
        assert template.main(["99"]) == 7
        serve.assert_called_once_with(99)

    @pytest.mark.parametrize("refused", [False, True])
    def test_does_not_serve_without_parent_death_protection(self, monkeypatch, refused):
        import ctypes
        from types import SimpleNamespace

        monkeypatch.setattr(template.sys, "platform", "linux")
        monkeypatch.setattr(
            ctypes,
            "CDLL",
            lambda *args, **kwargs: SimpleNamespace(prctl=lambda *args: int(refused)),
        )
        monkeypatch.setattr(template.os, "getppid", lambda: 1)
        if refused:
            with pytest.raises(OSError, match="PR_SET_PDEATHSIG"):
                template.serve(99)
        else:
            assert template.serve(99) == 0


class TestVerifier:
    def test_refuses_verification_when_its_threads_cannot_be_counted(self, monkeypatch):
        monkeypatch.setattr(template.threading, "active_count", lambda: 1)
        monkeypatch.setattr(template.os, "listdir", Mock(side_effect=OSError))
        blocked = Mock(side_effect=AssertionError("unexpected fork"))
        monkeypatch.setattr(template.os, "fork", blocked)

        assert template._isolated_probe(lambda: 0) is None
        blocked.assert_not_called()

    def test_reaps_a_verifier_that_ended_before_it_was_stopped(self, monkeypatch):
        monkeypatch.setattr(template, "_single_threaded", lambda: True)
        monkeypatch.setattr(template.os, "fork", lambda: 81)
        monkeypatch.setattr(template.os, "pidfd_open", Mock(side_effect=OSError))
        monkeypatch.setattr(template.os, "kill", Mock(side_effect=ProcessLookupError))
        wait = Mock(return_value=(81, 0))
        monkeypatch.setattr(template.os, "waitpid", wait)

        assert template._isolated_probe(lambda: 0, 1) is None
        wait.assert_called_once_with(81, 0)

    def test_refuses_verification_when_a_native_thread_is_present(self, monkeypatch):
        monkeypatch.setattr(template.threading, "active_count", lambda: 1)
        monkeypatch.setattr(template.os, "listdir", lambda _: ["12", "13"])

        blocked = Mock(side_effect=AssertionError("unexpected fork"))
        monkeypatch.setattr(template.os, "fork", blocked)
        assert template._isolated_probe(lambda: 0) is None
        blocked.assert_not_called()

    def test_cleans_up_a_verifier_when_its_watcher_fails(self, monkeypatch):
        monkeypatch.setattr(template, "_single_threaded", lambda: True)
        monkeypatch.setattr(template.os, "fork", lambda: 81)
        monkeypatch.setattr(template.os, "pidfd_open", Mock(side_effect=OSError))
        kill = Mock()
        wait = Mock(return_value=(81, -1))
        monkeypatch.setattr(template.os, "kill", kill)
        monkeypatch.setattr(template.os, "waitpid", wait)

        assert template._isolated_probe(lambda: 0, 1) is None
        kill.assert_called_once_with(81, template.signal.SIGKILL)
        wait.assert_called_once_with(81, 0)

    def test_does_not_qualify_when_a_verifier_cannot_fork(self, monkeypatch):
        monkeypatch.setattr(template, "_single_threaded", lambda: True)
        monkeypatch.setattr(template.os, "fork", Mock(side_effect=OSError))
        assert template._isolated_probe(lambda: 1, 1) is None
