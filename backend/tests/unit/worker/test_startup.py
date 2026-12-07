"""``python -m app.worker``: what a worker checks before it runs any Job.

A worker only makes sense as a worker, on a topology that can share work (the
whole lifecycle runs for real in ``tests/e2e/test_split_topology.py``). It
never migrates: it waits for the API to bring the schema to this build's
head, tolerating a database that is still starting, and gives up with a clear
error rather than running against a schema it was not written for. It never
sets the vault up either: it waits for the API's first-run setup, because the
configuration it binds is read once.
"""

from __future__ import annotations

import signal

import pytest

from app import worker
from app.core.config import ProcessRole, _overlay


@pytest.fixture
def instant(monkeypatch) -> None:
    monkeypatch.setattr(worker, "_SCHEMA_WAIT_S", 0.0)
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)


def _answers(monkeypatch, *answers) -> list:
    remaining = list(answers)
    asked: list = []

    def current() -> bool:
        answer = remaining.pop(0)
        asked.append(answer)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(worker, "_schema_current", current)
    return asked


class TestWaitForSchema:
    def test_returns_once_the_api_has_migrated(self, monkeypatch, instant) -> None:
        asked = _answers(monkeypatch, False, False, True)

        worker.wait_for_schema(timeout=60)

        assert asked == [False, False, True]

    def test_tolerates_a_database_that_is_still_starting(
        self, monkeypatch, instant
    ) -> None:
        asked = _answers(monkeypatch, ConnectionError("refused"), True)

        worker.wait_for_schema(timeout=60)

        assert len(asked) == 2

    def test_gives_up_on_a_schema_that_never_arrives(
        self, monkeypatch, instant
    ) -> None:
        _answers(monkeypatch, False)

        with pytest.raises(RuntimeError, match="migration head"):
            worker.wait_for_schema(timeout=0)


class TestWaitForSetup:
    @staticmethod
    def _setup_answers(monkeypatch, *answers: bool) -> list[bool]:
        remaining = list(answers)
        asked: list[bool] = []

        def set_up() -> bool:
            asked.append(remaining.pop(0))
            return asked[-1]

        monkeypatch.setattr(worker, "_vault_set_up", set_up)
        return asked

    def test_returns_once_setup_has_finished(self, monkeypatch, instant) -> None:
        import threading

        asked = self._setup_answers(monkeypatch, False, False, True)

        assert worker.wait_for_setup(threading.Event()) is True
        assert asked == [False, False, True]

    def test_gives_up_quietly_when_stopped_first(self, monkeypatch, instant) -> None:
        import threading

        self._setup_answers(monkeypatch, False)
        stop = threading.Event()
        stop.set()

        assert worker.wait_for_setup(stop) is False


class TestMain:
    def test_refuses_to_run_outside_the_worker_role(self) -> None:
        with pytest.raises(SystemExit, match="VAULT_PROCESS_ROLE=worker"):
            worker.main()

    def test_refuses_a_topology_before_waiting_for_anything(self, monkeypatch) -> None:
        # SQLite cannot be shared by processes; the refusal must come first,
        # not after ten minutes of waiting for a schema.
        _overlay["process_role"] = ProcessRole.WORKER
        waited: list[bool] = []
        monkeypatch.setattr(worker, "wait_for_schema", lambda: waited.append(True))

        with pytest.raises(RuntimeError, match="requires PostgreSQL"):
            worker.main()

        assert waited == []

    @pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
    def test_runs_jobs_until_signalled_then_stops_the_engine(
        self, monkeypatch, signum: int
    ) -> None:
        from app.bootstrap import lifecycle, work
        from app.runtime import realtime

        _overlay["process_role"] = ProcessRole.WORKER
        steps: list[str] = []
        handlers: dict[int, object] = {}
        monkeypatch.setattr(work, "validate_topology", lambda: steps.append("check"))
        monkeypatch.setattr(worker, "wait_for_schema", lambda: steps.append("schema"))
        monkeypatch.setattr(
            worker, "wait_for_setup", lambda _stop: steps.append("setup") or True
        )
        monkeypatch.setattr(
            lifecycle, "prepare_process", lambda *, owner: steps.append(f"bind:{owner}")
        )
        monkeypatch.setattr(
            realtime, "build_event_bus", lambda *, listen: f"bus:listen={listen}"
        )
        monkeypatch.setattr(
            worker.signal,
            "signal",
            lambda sig, handler: handlers.__setitem__(sig, handler),
        )

        def start(*, publisher) -> None:
            steps.append(f"start:{publisher}")
            handlers[signum](signum, None)  # type: ignore[operator]

        monkeypatch.setattr(work, "start", start)
        monkeypatch.setattr(work, "stop", lambda: steps.append("stop"))

        assert worker.main() == 0
        assert steps == [
            "check",
            "schema",
            "setup",
            "bind:False",
            "start:bus:listen=False",
            "stop",
        ]
        assert set(handlers) == {signal.SIGTERM, signal.SIGINT}

    def test_leaves_the_search_bindings_as_it_found_them(self, monkeypatch) -> None:
        # Library search reads whichever provider is bound; a worker that
        # returned with its own still bound would change every later search.
        from app.bootstrap import lifecycle, work
        from app.db import content_search, projections
        from app.runtime import realtime

        _overlay["process_role"] = ProcessRole.WORKER
        before = (content_search._search, projections._projection)

        class Stopped:
            def set(self) -> None: ...

            def wait(self) -> bool:
                return True

        monkeypatch.setattr(work, "validate_topology", lambda: None)
        monkeypatch.setattr(worker, "wait_for_schema", lambda: None)
        monkeypatch.setattr(worker, "wait_for_setup", lambda _stop: True)
        monkeypatch.setattr(lifecycle, "prepare_process", lambda *, owner: None)
        monkeypatch.setattr(realtime, "build_event_bus", lambda *, listen: None)
        monkeypatch.setattr(worker.signal, "signal", lambda *_args: None)
        monkeypatch.setattr(work, "start", lambda *, publisher: None)
        monkeypatch.setattr(work, "stop", lambda: None)
        monkeypatch.setattr(worker.threading, "Event", Stopped)

        assert worker.main() == 0
        assert (content_search._search, projections._projection) == before


    def test_binds_nothing_when_stopped_before_setup(self, monkeypatch) -> None:
        from app.bootstrap import lifecycle, work

        _overlay["process_role"] = ProcessRole.WORKER
        bound: list[bool] = []
        monkeypatch.setattr(work, "validate_topology", lambda: None)
        monkeypatch.setattr(worker, "wait_for_schema", lambda: None)
        monkeypatch.setattr(worker, "wait_for_setup", lambda _stop: False)
        monkeypatch.setattr(
            lifecycle, "prepare_process", lambda *, owner: bound.append(owner)
        )
        monkeypatch.setattr(worker.signal, "signal", lambda *_args: None)

        assert (worker.main(), bound) == (0, [])
