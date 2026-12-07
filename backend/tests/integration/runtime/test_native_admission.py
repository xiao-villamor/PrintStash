"""Resource credits coordinate real processes and outlive a killed launcher."""

from __future__ import annotations

import ctypes
import json
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.modules.media.worker_bootstrap import reap_descendants
from app.runtime.native_admission import (
    AdmissionCorrupted,
    AdmissionTooLarge,
    LocalResourcePool,
    NativePermit,
    Resources,
)
from tests.paths import BACKEND_DIR


@pytest.fixture
def waiter():
    """Observe a second failed admission poll, without timing a negative result."""
    polled = threading.Event()
    calls = 0

    def checkpoint():
        nonlocal calls
        calls += 1
        if calls >= 3:
            polled.set()

    return polled, checkpoint


@pytest.fixture
def orphan(tmp_path, request):
    """Reap this probe's descendants even if readiness or an assertion fails."""
    libc = ctypes.CDLL(None, use_errno=True)
    prior = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(prior), 0, 0, 0) == 0
    assert libc.prctl(36, 1, 0, 0, 0) == 0
    parent = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "tests.fakes.native_admission_process",
            getattr(request, "param", "orphan"),
            str(tmp_path),
        ],
        cwd=BACKEND_DIR,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    child = None
    try:
        assert parent.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(parent.stdout, selectors.EVENT_READ)
            assert selector.select(10), "orphan probe did not become ready"
        child = json.loads(parent.stdout.readline())["child"]
        yield parent, child
    finally:
        try:
            os.killpg(parent.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        parent.wait(timeout=5)
        reap_descendants(parent.pid)
        if (
            getattr(request, "param", "orphan") == "guarded-orphan"
            and child is not None
        ):
            try:
                os.killpg(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            reap_descendants(child)
        assert libc.prctl(36, prior.value, 0, 0, 0) == 0
        if parent.stdout is not None:
            parent.stdout.close()
        if parent.stdin is not None:
            parent.stdin.close()


class TestLocalResourcePool:
    def test_admits_concurrent_claims_by_resident_credit(self, tmp_path):
        pool = LocalResourcePool(tmp_path)
        capacity = Resources(2, 100)

        def checkpoint():
            assert time.monotonic() < deadline, "claims should fit together"

        deadline = time.monotonic() + 3
        with (
            pool.reserve(
                Resources(1, 65), capacity, hard_bytes=100, checkpoint=checkpoint
            ),
            pool.reserve(
                Resources(1, 35), capacity, hard_bytes=70, checkpoint=checkpoint
            ) as permit,
        ):
            assert permit.resources == Resources(1, 35)

    def test_inherits_the_hard_worker_ceiling(self, tmp_path):
        pool = LocalResourcePool(tmp_path)
        capacity = Resources(2, 100)

        with (
            pool.reserve(
                Resources(1, 65), capacity, hard_bytes=100, checkpoint=lambda: None
            ) as parent,
            NativePermit.inherit(parent.fileno, parent.path) as child,
        ):
            assert child.hard_bytes == 100

    @pytest.mark.parametrize(
        "hard", [64, 101, True], ids=["below-credit", "above-pool", "boolean"]
    )
    def test_refuses_an_invalid_hard_ceiling(self, tmp_path, hard):
        pool = LocalResourcePool(tmp_path)

        with (
            pytest.raises(ValueError, match="invalid hard resource ceiling"),
            pool.reserve(
                Resources(1, 65),
                Resources(2, 100),
                hard_bytes=hard,
                checkpoint=lambda: None,
            ),
        ):
            pytest.fail("invalid hard ceiling received admission")

    def test_observes_changed_live_admission_receipts(self, tmp_path):
        from contextlib import ExitStack
        from dataclasses import replace

        from app.runtime.native_admission import _Ticket

        pool = LocalResourcePool(tmp_path)
        with pool.reserve(
            Resources(1, 40), Resources(2, 100), checkpoint=lambda: None
        ) as permit:
            with ExitStack() as recovery, pool._coordinator(lambda: None):
                original = pool._live(recovery)[0][0]
                changed = replace(original, request=Resources(1, 41), hard_bytes=41)
                with permit.path.open("r+b", buffering=0) as handle:
                    pool._write(handle, changed)
                live, _ = pool._live(recovery)

                assert live == [changed]
                assert _Ticket.read(permit.fileno).request.bytes == 41

    def test_observes_a_state_rewrite_within_one_timestamp_tick(
        self, tmp_path, monkeypatch
    ):
        """Coarse file clocks: a same-size rewrite can keep every stat field.

        An admitted claim read back as QUEUED stays the queue head, and every
        later claim waits behind it until it ends (seen at 3 CPU / 8 GB).
        """
        from contextlib import ExitStack
        from dataclasses import replace

        from app.runtime import native_admission
        from app.runtime.native_admission import _State

        pool = LocalResourcePool(tmp_path)
        with pool.reserve(
            Resources(1, 40), Resources(2, 100), checkpoint=lambda: None
        ) as permit:
            frozen = os.fstat(permit.fileno)
            monkeypatch.setattr(native_admission.os, "fstat", lambda _fd: frozen)
            with ExitStack() as recovery, pool._coordinator(lambda: None):
                (active,) = pool._live(recovery)[0]
                queued = replace(active, state=_State.QUEUED)
                assert len(queued.encode()) == len(active.encode())
                with permit.path.open("r+b", buffering=0) as handle:
                    pool._write(handle, queued)

                assert pool._live(recovery)[0] == [queued]

    def test_rejects_corrupted_cached_receipts(self, tmp_path):
        from contextlib import ExitStack

        pool = LocalResourcePool(tmp_path)
        with pool.reserve(
            Resources(1, 40), Resources(2, 100), checkpoint=lambda: None
        ) as permit:
            with ExitStack() as recovery, pool._coordinator(lambda: None):
                pool._live(recovery)
                permit.path.write_bytes(b"corrupt")

                with pytest.raises(AdmissionCorrupted, match="invalid live"):
                    pool._live(recovery)

    def test_reclaims_closed_cached_receipts(self, tmp_path):
        pool = LocalResourcePool(tmp_path)
        with pool.reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ):
            assert pool.has_waiters(checkpoint=lambda: None) is False

        with pool.reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            assert permit.resources == Resources(1, 100)
            assert len(list(tmp_path.glob("*.ticket"))) == 1

    def test_admits_simultaneous_claims_within_capacity(self, tmp_path):
        pool = LocalResourcePool(tmp_path)
        with pool.reserve(Resources(1, 40), Resources(2, 100), checkpoint=lambda: None):
            with LocalResourcePool(tmp_path).reserve(
                Resources(1, 40), Resources(2, 100), checkpoint=lambda: None
            ) as other:
                assert other.resources == Resources(1, 40)

    def test_large_claim_waits_for_memory(self, tmp_path, waiter):
        pool = LocalResourcePool(tmp_path)
        polled, checkpoint = waiter
        released = threading.Event()

        def claim():
            with pool.reserve(
                Resources(1, 80), Resources(2, 100), checkpoint=checkpoint
            ):
                return released.is_set()

        with ThreadPoolExecutor(1) as executor:
            with pool.reserve(
                Resources(1, 40), Resources(2, 100), checkpoint=lambda: None
            ):
                future = executor.submit(claim)
                assert polled.wait(5)
                assert not future.done()
                released.set()
            assert future.result(timeout=5) is True

    def test_wakes_a_waiter_when_this_process_releases(self, tmp_path, monkeypatch):
        from app.runtime import native_admission

        # Far beyond the test's patience: only the release itself can wake it.
        monkeypatch.setattr(native_admission, "_WAIT_SECONDS", 60.0)
        pool = LocalResourcePool(tmp_path)

        def claim():
            with pool.reserve(
                Resources(1, 80), Resources(2, 100), checkpoint=lambda: None
            ):
                return True

        with ThreadPoolExecutor(1) as executor:
            with pool.reserve(
                Resources(1, 40), Resources(2, 100), checkpoint=lambda: None
            ):
                future = executor.submit(claim)
                deadline = time.monotonic() + 5
                while not pool.has_waiters(checkpoint=lambda: None):
                    assert time.monotonic() < deadline, "the claim never queued"
                    time.sleep(0.01)
            assert future.result(timeout=5) is True

    def test_fails_closed_when_its_queued_ticket_disappears(self, tmp_path):
        pool = LocalResourcePool(tmp_path)
        calls = 0

        def remove_queued():
            nonlocal calls
            calls += 1
            if calls == 3:
                ticket = next(
                    path
                    for path in tmp_path.glob("*.ticket")
                    if json.loads(path.read_text())["state"] == "queued"
                )
                ticket.unlink()
            if calls == 4:
                raise TimeoutError("lost ticket kept waiting")

        with pool.reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ):
            with pytest.raises(AdmissionCorrupted, match="disappeared"):
                with pool.reserve(
                    Resources(1, 100), Resources(1, 100), checkpoint=remove_queued
                ):
                    pytest.fail("missing ticket was admitted")

    @pytest.mark.parametrize(
        "field,value",
        [
            ("state", "active"),
            ("request", [1, 50]),
            ("capacity", [2, 200]),
            ("order", 0),
            ("priority", "backfill"),
        ],
        ids=["state", "request", "capacity", "order", "priority"],
    )
    def test_refuses_mutation_of_its_registered_claim(self, tmp_path, field, value):
        pool = LocalResourcePool(tmp_path)
        calls = 0

        def mutate():
            nonlocal calls
            calls += 1
            if calls == 2:
                path = next(tmp_path.glob("*.ticket"))
                ticket = json.loads(path.read_text())
                ticket[field] = value
                path.write_text(json.dumps(ticket))
            elif calls > 2:
                raise TimeoutError("changed claim kept waiting")

        with pytest.raises(AdmissionCorrupted, match="changed"):
            with pool.reserve(Resources(1, 100), Resources(1, 100), checkpoint=mutate):
                pytest.fail("modified claim was admitted")

    def test_fifo_starts_when_the_claim_is_registered(self, tmp_path):
        pool = LocalResourcePool(tmp_path)
        delayed = threading.Event()
        resume = threading.Event()
        first_queued = threading.Event()
        delayed_queued = threading.Event()
        observed = []

        def claim(name, queued, pause=False):
            calls = 0

            def check():
                nonlocal calls
                calls += 1
                if pause and calls == 1:
                    delayed.set()
                    assert resume.wait(5)
                if calls >= 3:
                    queued.set()

            with pool.reserve(Resources(1, 100), Resources(1, 100), checkpoint=check):
                observed.append(name)

        with ThreadPoolExecutor(2) as executor:
            try:
                with pool.reserve(
                    Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
                ):
                    late = executor.submit(claim, "delayed", delayed_queued, True)
                    assert delayed.wait(5)
                    first = executor.submit(claim, "registered", first_queued)
                    assert first_queued.wait(5)
                    resume.set()
                    assert delayed_queued.wait(5)
            finally:
                resume.set()
            first.result(timeout=5)
            late.result(timeout=5)
        assert observed == ["registered", "delayed"]

    def test_refuses_a_claim_exceeding_total_capacity(self, tmp_path):
        with pytest.raises(AdmissionTooLarge):
            with LocalResourcePool(tmp_path).reserve(
                Resources(1, 101), Resources(2, 100), checkpoint=lambda: None
            ):
                pytest.fail("oversized claim was admitted")

    def test_waits_for_prior_configuration_to_drain(self, tmp_path, waiter):
        pool = LocalResourcePool(tmp_path)
        polled, checkpoint = waiter
        released = threading.Event()

        def claim():
            with pool.reserve(
                Resources(1, 10), Resources(4, 1000), checkpoint=checkpoint
            ):
                return released.is_set()

        with ThreadPoolExecutor(1) as executor:
            with pool.reserve(
                Resources(1, 10), Resources(2, 100), checkpoint=lambda: None
            ):
                future = executor.submit(claim)
                assert polled.wait(5)
                assert not future.done()
                released.set()
            assert future.result(timeout=5) is True

    def test_reclaims_abandoned_invalid_ticket(self, tmp_path):
        (tmp_path / "abandoned.ticket").write_text("truncated")

        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            assert permit.resources == Resources(1, 100)
            assert not (tmp_path / "abandoned.ticket").exists()

    def test_refuses_corrupted_live_ticket(self, tmp_path):
        import fcntl

        bad = tmp_path / "bad.ticket"
        with bad.open("wb") as handle:
            handle.write(b"truncated")
            handle.flush()
            fcntl.flock(handle, fcntl.LOCK_EX)

            with pytest.raises(AdmissionCorrupted):
                with LocalResourcePool(tmp_path).reserve(
                    Resources(1, 1), Resources(1, 100), checkpoint=lambda: None
                ):
                    pytest.fail("corrupt live credit was ignored")

    def test_cancelled_waiter_leaves_capacity_available(self, tmp_path):
        pool = LocalResourcePool(tmp_path)
        calls = 0

        def withdraw():
            nonlocal calls
            calls += 1
            if calls == 3:
                raise InterruptedError("withdrawn")

        with pool.reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ):
            with pytest.raises(InterruptedError, match="withdrawn"):
                with pool.reserve(
                    Resources(1, 100), Resources(1, 100), checkpoint=withdraw
                ):
                    pytest.fail("waiting claim unexpectedly admitted")

        with pool.reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            assert permit.resources == Resources(1, 100)

    def test_closed_permit_cannot_supply_descriptor(self, tmp_path):
        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            assert permit.resources == Resources(1, 100)

        with pytest.raises(ValueError, match="closed"):
            _ = permit.fileno

    def test_inherits_without_procfs(self, tmp_path, monkeypatch):
        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            ticket = next(tmp_path.glob("*.ticket"))
            original = os.open

            def open_path(path, *args, **kwargs):
                if str(path).startswith("/proc/"):
                    raise FileNotFoundError("procfs unavailable")
                return original(path, *args, **kwargs)

            monkeypatch.setattr(os, "open", open_path)
            with NativePermit.inherit(permit.fileno, ticket) as inherited:
                assert inherited.resources == permit.resources
                assert inherited.identity == permit.identity
                assert inherited.path == ticket

    def test_refuses_replaced_ticket_path(self, tmp_path):
        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            ticket = next(tmp_path.glob("*.ticket"))
            payload = ticket.read_bytes()
            ticket.unlink()
            ticket.write_bytes(payload)
            with pytest.raises(AdmissionCorrupted, match="identity"):
                with NativePermit.inherit(permit.fileno, ticket):
                    pytest.fail("replaced path supplied authority")

    def test_refuses_inherited_ticket_without_live_credit(self, tmp_path):
        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ):
            pass
        ticket = next(tmp_path.glob("*.ticket"))

        with ticket.open("rb") as descriptor:
            with pytest.raises(AdmissionCorrupted, match="no held credit"):
                with NativePermit.inherit(descriptor.fileno(), ticket):
                    pytest.fail("unheld ticket was inherited")

    def test_rejects_a_reopened_descriptor_to_another_owners_credit(self, tmp_path):
        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ):
            ticket = next(tmp_path.glob("*.ticket"))
            with ticket.open("r+b") as other:
                with pytest.raises(AdmissionCorrupted, match="does not own credit"):
                    with NativePermit.inherit(other.fileno(), ticket):
                        pytest.fail("a different file description borrowed the credit")

    def test_refuses_inherited_queued_ticket(self, tmp_path):
        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            ticket = next(tmp_path.glob("*.ticket"))
            document = json.loads(ticket.read_text())
            document["state"] = "queued"
            ticket.write_text(json.dumps(document))

            with pytest.raises(AdmissionCorrupted, match="not active"):
                with NativePermit.inherit(permit.fileno, ticket):
                    pytest.fail("queued ticket was treated as active")

    def test_small_claim_starts_past_a_young_large_waiter(self, tmp_path, waiter):
        pool = LocalResourcePool(tmp_path)
        polled, checkpoint = waiter
        large_active, small_active = threading.Event(), threading.Event()

        def large():
            with pool.reserve(
                Resources(1, 80), Resources(3, 100), checkpoint=checkpoint
            ):
                large_active.set()

        def small():
            with pool.reserve(
                Resources(1, 40), Resources(3, 100), checkpoint=lambda: None
            ):
                small_active.set()

        with ThreadPoolExecutor(2) as executor:
            with pool.reserve(
                Resources(1, 40), Resources(3, 100), checkpoint=lambda: None
            ):
                first = executor.submit(large)
                assert polled.wait(5)
                second = executor.submit(small)
                second.result(timeout=5)
                assert small_active.is_set()
                assert not large_active.is_set()
            first.result(timeout=5)
        assert large_active.is_set()

    def test_large_waiter_precedes_later_small_claims_after_bypass_window(
        self, tmp_path, waiter, monkeypatch
    ):
        from app.runtime import native_admission

        clock = [1_000_000_000]
        monkeypatch.setattr(native_admission.time, "monotonic_ns", lambda: clock[0])
        pool = LocalResourcePool(tmp_path)
        polled, checkpoint = waiter
        large_active = threading.Event()
        release_large = threading.Event()
        small_active = threading.Event()
        small_polls = 0
        small_polled = threading.Event()

        def small_checkpoint():
            nonlocal small_polls
            small_polls += 1
            if small_polls >= 3:
                small_polled.set()

        def large():
            with pool.reserve(
                Resources(1, 80), Resources(3, 100), checkpoint=checkpoint
            ):
                large_active.set()
                assert release_large.wait(5)

        def small():
            with pool.reserve(
                Resources(1, 40), Resources(3, 100), checkpoint=small_checkpoint
            ):
                small_active.set()

        with ThreadPoolExecutor(2) as executor:
            try:
                with pool.reserve(
                    Resources(1, 40), Resources(3, 100), checkpoint=lambda: None
                ):
                    first = executor.submit(large)
                    assert polled.wait(5)
                    clock[0] += native_admission._BYPASS_MAX_WAIT_NS
                    second = executor.submit(small)
                    assert small_polled.wait(5)
                    assert not small_active.is_set()
                assert large_active.wait(5)
                assert not small_active.is_set()
            finally:
                release_large.set()
            first.result(timeout=5)
            second.result(timeout=5)
        assert small_active.is_set()

    def test_a_later_claim_that_does_not_fit_keeps_its_place(self, tmp_path, waiter):
        pool = LocalResourcePool(tmp_path)
        polled, checkpoint = waiter
        observed = []
        later_polls = 0
        later_polled = threading.Event()

        def later_checkpoint():
            nonlocal later_polls
            later_polls += 1
            if later_polls >= 3:
                later_polled.set()

        def claim(name, amount, check):
            with pool.reserve(amount, Resources(3, 100), checkpoint=check):
                observed.append(name)

        with ThreadPoolExecutor(2) as executor:
            with pool.reserve(
                Resources(1, 40), Resources(3, 100), checkpoint=lambda: None
            ):
                first = executor.submit(claim, "large", Resources(1, 80), checkpoint)
                assert polled.wait(5)
                second = executor.submit(
                    claim, "later", Resources(1, 70), later_checkpoint
                )
                assert later_polled.wait(5)
                assert observed == []
            first.result(timeout=5)
            second.result(timeout=5)
        assert observed == ["large", "later"]

    def test_backfill_does_not_pass_a_young_interactive_waiter(self, tmp_path, waiter):
        from app.core.work_priority import WorkPriority

        pool = LocalResourcePool(tmp_path)
        polled, checkpoint = waiter
        observed = []
        backfill_polls = 0
        backfill_polled = threading.Event()

        def backfill_checkpoint():
            nonlocal backfill_polls
            backfill_polls += 1
            if backfill_polls >= 3:
                backfill_polled.set()

        def claim(name, amount, check, priority):
            with pool.reserve(
                amount, Resources(3, 100), checkpoint=check, priority=priority
            ):
                observed.append(name)

        with ThreadPoolExecutor(2) as executor:
            with pool.reserve(
                Resources(1, 40), Resources(3, 100), checkpoint=lambda: None
            ):
                first = executor.submit(
                    claim,
                    "interactive",
                    Resources(1, 80),
                    checkpoint,
                    WorkPriority.INTERACTIVE,
                )
                assert polled.wait(5)
                second = executor.submit(
                    claim,
                    "backfill",
                    Resources(1, 30),
                    backfill_checkpoint,
                    WorkPriority.BACKFILL,
                )
                assert backfill_polled.wait(5)
                assert observed == []
            first.result(timeout=5)
            second.result(timeout=5)
        assert observed == ["interactive", "backfill"]

    def test_slow_checkpoint_does_not_hold_coordinator(self, tmp_path):
        blocked = threading.Event()
        resume = threading.Event()
        pool = LocalResourcePool(tmp_path)

        def checkpoint():
            blocked.set()
            assert resume.wait(5)

        def first():
            with pool.reserve(
                Resources(1, 100), Resources(1, 100), checkpoint=checkpoint
            ):
                return True

        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(first)
            try:
                assert blocked.wait(5)
                with pool.reserve(
                    Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
                ) as permit:
                    assert permit.resources == Resources(1, 100)
            finally:
                resume.set()
            assert future.result(timeout=5) is True

    def test_child_retains_credit_after_parent_death(self, tmp_path, waiter, orphan):
        parent, child = orphan
        polled, checkpoint = waiter
        released = threading.Event()

        def claim():
            with LocalResourcePool(tmp_path).reserve(
                Resources(1, 100), Resources(1, 100), checkpoint=checkpoint
            ):
                return released.is_set()

        parent.kill()
        parent.wait(timeout=5)
        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(claim)
            try:
                assert polled.wait(5)
                assert not future.done()
                released.set()
            finally:
                os.kill(child, signal.SIGKILL)
            assert future.result(timeout=5) is True

    @pytest.mark.parametrize("orphan", ["guarded-orphan"], indirect=True)
    def test_guardian_retains_credit_until_exec_descendants_exit(
        self, tmp_path, orphan
    ):
        from app.modules.media.native_process import process_tree_rss_bytes

        parent, native = orphan
        descendants = json.loads((tmp_path / "native-pids.json").read_text())
        parent.kill()
        parent.wait(timeout=5)
        pool = LocalResourcePool(tmp_path)
        resources = Resources(1, 256 * 1024**2)

        deadline = time.monotonic() + 10

        def check_deadline():
            if time.monotonic() >= deadline:
                raise TimeoutError("guardian did not release resource credit")

        with pool.reserve(resources, resources, checkpoint=check_deadline):
            assert process_tree_rss_bytes(native) in (None, 0)
            assert process_tree_rss_bytes(descendants[1]) in (None, 0)
            assert not (tmp_path / "printstash-mesh-guarded").exists()


class TestHasWaiters:
    def test_active_claim_is_not_queue_pressure(self, tmp_path):
        pool = LocalResourcePool(tmp_path)
        with pool.reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ):
            assert not pool.has_waiters(checkpoint=lambda: None)

    def test_observes_registered_waiter(self, tmp_path, waiter):
        pool = LocalResourcePool(tmp_path)
        polled, checkpoint = waiter

        def contender():
            with pool.reserve(
                Resources(1, 100), Resources(1, 100), checkpoint=checkpoint
            ):
                return True

        with ThreadPoolExecutor(1) as executor:
            with pool.reserve(
                Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
            ):
                future = executor.submit(contender)
                assert polled.wait(5)
                assert pool.has_waiters(checkpoint=lambda: None)
            assert future.result(timeout=5)
        assert not pool.has_waiters(checkpoint=lambda: None)

    def test_checkpoint_runs_outside_coordinator(self, tmp_path):
        import fcntl

        pool = LocalResourcePool(tmp_path)
        with pool.reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ):

            def check():
                with (tmp_path / "coordinator").open("r+b") as handle:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

            assert not pool.has_waiters(checkpoint=check)


class TestNamespace:
    def test_shared_ledger_retains_credit_across_pid_namespace(self, tmp_path, waiter):
        from pathlib import Path

        probe = subprocess.run(
            [
                "unshare",
                "--user",
                "--map-root-user",
                "--pid",
                "--fork",
                "/usr/bin/true",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert probe.returncode == 0, (
            "PID namespace qualification requires unshare user/PID namespaces; "
            "configure the Linux test host to allow namespace creation: " + probe.stderr
        )
        pool = LocalResourcePool(tmp_path)
        amount = Resources(1, 100)
        launcher = None
        polled, observe_wait = waiter
        deadline = time.monotonic() + 10

        def checkpoint():
            observe_wait()
            if time.monotonic() >= deadline:
                raise TimeoutError("namespace credit was not reclaimed")

        def replacement():
            with pool.reserve(amount, amount, checkpoint=checkpoint) as permit:
                return permit.identity

        try:
            with pool.reserve(amount, amount, checkpoint=lambda: None) as original:
                launcher = subprocess.Popen(
                    [
                        "unshare",
                        "--user",
                        "--map-root-user",
                        "--pid",
                        "--fork",
                        "--kill-child=SIGKILL",
                        sys.executable,
                        "-m",
                        "tests.fakes.native_namespace_process",
                        str(original.fileno),
                        str(original.path),
                    ],
                    cwd=BACKEND_DIR,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    pass_fds=(original.fileno,),
                    text=True,
                )
                assert launcher.stdout is not None
                with selectors.DefaultSelector() as readiness:
                    readiness.register(launcher.stdout, selectors.EVENT_READ)
                    assert readiness.select(5), (
                        "namespace worker did not announce readiness"
                    )
                reported = json.loads(launcher.stdout.readline())
                assert reported["pid"] == 1
                assert (
                    reported["pid_namespace"] != Path("/proc/self/ns/pid").stat().st_ino
                )
                assert reported["identity"] == original.identity
                assert reported["slots"] == amount.slots
                assert reported["bytes"] == amount.bytes
            with pytest.raises(ValueError):
                _ = original.fileno
            with ThreadPoolExecutor(1) as executor:
                future = executor.submit(replacement)
                try:
                    assert polled.wait(5)
                    assert not future.done(), (
                        "namespace holder released its live credit"
                    )
                    assert launcher.stdin is not None
                    launcher.stdin.write("release\n")
                    launcher.stdin.flush()
                    assert launcher.wait(timeout=5) == 0
                    assert future.result(timeout=5) != original.identity
                finally:
                    if launcher.poll() is None:
                        launcher.kill()
                        launcher.wait(timeout=5)
        finally:
            if launcher is not None:
                if launcher.poll() is None:
                    launcher.kill()
                    launcher.wait(timeout=5)
                for stream in (launcher.stdin, launcher.stdout, launcher.stderr):
                    if stream is not None:
                        stream.close()


class TestPriorityAdmission:
    def test_interactive_precedes_queued_backfill(self, tmp_path):
        from app.core.work_priority import WorkPriority

        pool = LocalResourcePool(tmp_path)
        first_queued, second_queued = threading.Event(), threading.Event()
        observed = []

        def claim(priority, queued):
            calls = 0

            def check():
                nonlocal calls
                calls += 1
                if calls >= 3:
                    queued.set()

            with pool.reserve(
                Resources(1, 100),
                Resources(1, 100),
                checkpoint=check,
                priority=priority,
            ):
                observed.append(priority)

        with ThreadPoolExecutor(2) as executor:
            with pool.reserve(
                Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
            ):
                backfill = executor.submit(claim, WorkPriority.BACKFILL, first_queued)
                assert first_queued.wait(5)
                interactive = executor.submit(
                    claim, WorkPriority.INTERACTIVE, second_queued
                )
                assert second_queued.wait(5)
            interactive.result(timeout=5)
            backfill.result(timeout=5)
        assert observed == [WorkPriority.INTERACTIVE, WorkPriority.BACKFILL]

    def test_aged_large_backfill_precedes_later_interactive(
        self, tmp_path, monkeypatch
    ):
        from app.core.work_priority import WorkPriority
        from app.runtime import native_admission

        clock = [1_000_000_000]
        monkeypatch.setattr(native_admission.time, "monotonic_ns", lambda: clock[0])
        pool = LocalResourcePool(tmp_path)
        large_queued, small_queued = threading.Event(), threading.Event()
        large_active, release_large, small_active = (
            threading.Event() for _ in range(3)
        )
        observed = []

        def claim(priority, amount, queued, active, release):
            calls = 0

            def check():
                nonlocal calls
                calls += 1
                if calls >= 3:
                    queued.set()

            with pool.reserve(
                amount, Resources(3, 100), checkpoint=check, priority=priority
            ):
                observed.append(priority)
                active.set()
                assert release.wait(5)

        with ThreadPoolExecutor(2) as executor:
            try:
                with pool.reserve(
                    Resources(1, 40), Resources(3, 100), checkpoint=lambda: None
                ):
                    large = executor.submit(
                        claim,
                        WorkPriority.BACKFILL,
                        Resources(1, 80),
                        large_queued,
                        large_active,
                        release_large,
                    )
                    assert large_queued.wait(5)
                    clock[0] += 31_000_000_000
                    small_release = threading.Event()
                    small_release.set()
                    small = executor.submit(
                        claim,
                        WorkPriority.INTERACTIVE,
                        Resources(1, 40),
                        small_queued,
                        small_active,
                        small_release,
                    )
                    assert small_queued.wait(5)
                assert large_active.wait(5)
                assert not small_active.is_set()
            finally:
                release_large.set()
            large.result(timeout=5)
            small.result(timeout=5)
        assert observed == [WorkPriority.BACKFILL, WorkPriority.INTERACTIVE]

    @pytest.mark.parametrize("priority", ["interactive", "backfill"])
    def test_preserves_fifo_within_priority(self, tmp_path, priority):
        from app.core.work_priority import WorkPriority

        priority = WorkPriority(priority)
        pool = LocalResourcePool(tmp_path)
        first_queued, second_queued = threading.Event(), threading.Event()
        observed = []

        def claim(name, queued):
            calls = 0

            def check():
                nonlocal calls
                calls += 1
                if calls >= 3:
                    queued.set()

            with pool.reserve(
                Resources(1, 100),
                Resources(1, 100),
                checkpoint=check,
                priority=priority,
            ):
                observed.append(name)

        with ThreadPoolExecutor(2) as executor:
            with pool.reserve(
                Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
            ):
                first = executor.submit(claim, "first", first_queued)
                assert first_queued.wait(5)
                second = executor.submit(claim, "second", second_queued)
                assert second_queued.wait(5)
            first.result(timeout=5)
            second.result(timeout=5)
        assert observed == ["first", "second"]

    @pytest.mark.parametrize("priority", ["interactive", None, True])
    def test_rejects_untyped_priority(self, tmp_path, priority):
        with pytest.raises(TypeError, match="WorkPriority"):
            with LocalResourcePool(tmp_path).reserve(
                Resources(1, 100),
                Resources(1, 100),
                checkpoint=lambda: None,
                priority=priority,
            ):
                pytest.fail("untyped priority was admitted")
        assert list(tmp_path.glob("*.ticket")) == []

    def test_accounts_for_inherited_legacy_ticket(self, tmp_path):
        amount = Resources(1, 100)
        with LocalResourcePool(tmp_path).reserve(
            amount, amount, checkpoint=lambda: None
        ) as original:
            receipt = json.loads(original.path.read_bytes())
            receipt["version"] = 1
            receipt.pop("priority")
            original.path.write_text(json.dumps(receipt))
            with NativePermit.inherit(original.fileno, original.path) as inherited:
                assert inherited.resources == amount
                assert inherited.identity == original.identity
            assert (
                LocalResourcePool(tmp_path).has_waiters(checkpoint=lambda: None)
                is False
            )

    @pytest.mark.parametrize("priority", ["unknown", None, 1])
    def test_refuses_invalid_live_priority(self, tmp_path, priority):
        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            receipt = json.loads(permit.path.read_bytes())
            receipt["priority"] = priority
            permit.path.write_text(json.dumps(receipt))
            with pytest.raises(
                AdmissionCorrupted, match="invalid live resource ticket"
            ):
                LocalResourcePool(tmp_path).has_waiters(checkpoint=lambda: None)

    def test_refuses_missing_current_priority(self, tmp_path):
        with LocalResourcePool(tmp_path).reserve(
            Resources(1, 100), Resources(1, 100), checkpoint=lambda: None
        ) as permit:
            receipt = json.loads(permit.path.read_bytes())
            assert receipt["version"] == 2
            receipt.pop("priority")
            permit.path.write_text(json.dumps(receipt))
            with pytest.raises(
                AdmissionCorrupted, match="invalid live resource ticket"
            ):
                LocalResourcePool(tmp_path).has_waiters(checkpoint=lambda: None)
