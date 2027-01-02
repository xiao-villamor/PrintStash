"""A restore that dies anywhere comes back whole, on one side or the other.

These are the promises, taken from docs/disaster-recovery.md, ADR 0003 and the
restore maintenance contract rather than from the code:

1. One side. Database, files, telemetry, meters and held print jobs are all the
   old vault or all the restored one. A vault that is between the two holds
   maintenance, so it says so and serves no change until a retry finishes.
2. Nothing old is lost. No file of the old vault is removed or rewritten.
3. Recovery can die too. Any number of interruptions, at any step, ends the same.
4. It settles. The start after a recovery finds nothing to do and changes nothing.
5. Nothing stays behind: no journal, staging or partial file, and no reservation
   once a retry has finished. A restore that died without a journal, before it
   began or after it ended, may leave one: it expires like that of any dead process.
6. It is reported. Finishing an interrupted restore records its completion.
7. A full disk is no different. The process lives on and cleans up, or fails to,
   and the same backup can be restored once there is room, restarted or not.
8. Nothing gets back in. From the first moment the restored database is in place,
   also while the vault waits for a retry, it accepts no session or key that had
   ended and offers no print to a printer.

A disk image stands for every interruption that leaves it. The walk starts at the
images one restore passes through, recovers from each of them, and adds every new
image those recoveries pass through, until there are none.
"""

from __future__ import annotations

import errno
import json
import os
import sqlite3
from collections import deque
from collections.abc import Callable, Collection
from contextlib import suppress
from functools import cache, partial
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from app.db.migrate import _alembic_config
from app.modules.backups.backup import (
    creation,
    recovery,
    restore,
    restore_journal,
    snapshot,
)
from app.runtime import maintenance
from tests.fakes import restore_process
from tests.integration._backup_harness import (
    BackupEnv,
    read_model_names,
    seed_model_with_blob,
)
from tests.integration._restore_interruption import (
    DiskImage,
    DurableSteps,
    FullDisk,
    Installation,
    Past,
    ProcessDied,
    RestorableVault,
    a_vault_with_a_past,
)

_READ_SCRIPTS = ScriptDirectory.from_config


@cache
def _scripts() -> ScriptDirectory:
    return _READ_SCRIPTS(_alembic_config("sqlite://"))


@pytest.fixture(autouse=True)
def _read_migrations_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Alembic parses every migration script again for each staged database."""

    def scripts(_config: Config) -> ScriptDirectory:
        return _scripts()

    monkeypatch.setattr(ScriptDirectory, "from_config", scripts)


class _Restores:
    """The two sides of one restore, and every way of interrupting it."""

    def __init__(self, vault: RestorableVault) -> None:
        self.vault = vault
        self.old = vault.contents()
        assert vault.ways_in() == {"session", "refresh token"}
        self.names, self.images = self.traced(vault.restore)
        self.new = vault.contents()
        assert self.old != self.new
        assert vault.ways_in() == frozenset()
        assert vault.outcome() == "restore.complete"

    def traced(
        self, attempt: Callable[[DurableSteps], object]
    ) -> tuple[list[str], list[DiskImage]]:
        """Run an attempt to its end, noting the image before each step."""
        images: list[DiskImage] = []
        steps = DurableSteps(
            self.vault.env.root, observe=lambda: images.append(self.vault.image())
        )
        attempt(steps)
        return steps.names, images

    def step(self, action: str) -> int:
        """The first step of an uninterrupted restore that is this action."""
        return next(number for number, name in enumerate(self.names) if action in name)

    def distinct(self) -> dict[DiskImage, int]:
        """Each image one restore passes through, with the first step that has it."""
        return {image: step for step, image in reversed(list(enumerate(self.images)))}

    def interrupt(self, interruptions: tuple[int, ...]) -> None:
        """From the original disk, die once at each of these steps in turn."""
        self.vault.rewind()
        for attempt, step in enumerate(interruptions):
            steps = DurableSteps(self.vault.env.root, die_before=step)
            run = self.vault.recover if attempt else self.vault.restore
            with pytest.raises(ProcessDied):
                run(steps)

    def run_out_of_room(self, step: int, *, stays_full: bool) -> None:
        """From the original disk, restore once with no room at this step."""
        self.vault.rewind()
        self.restore_without_room(step, self.names, stays_full=stays_full)

    def restore_without_room(
        self, step: int, names: list[str], *, stays_full: bool
    ) -> None:
        """Restore from the disk as it is; ``names`` are the steps it would take."""
        disk = FullDisk(self.vault.env.root, full_at=step, stays_full=stays_full)
        with suppress(Exception):
            self.vault.restore(disk)
        disk.make_room()
        assert _actions(disk.names[: step + 1]) == _actions(names[: step + 1])

    def retry(self) -> bool:
        """The administrator repeats the restore in the same process."""
        self.vault.restore()
        assert not maintenance.restore_in_progress()
        return True

    def restart_before_the_retry(self) -> bool:
        """The start may finish the restore itself; otherwise it is asked for."""
        return self.vault.recover() or self.retry()

    def start_again(self, images: list[DiskImage] | None = None) -> bool:
        """What the next process does. Says whether it had to finish the restore."""
        if images is None:
            return self.vault.recover(DurableSteps(self.vault.env.root))
        images += self.traced(self.vault.recover)[1]
        return self.vault.held

    def broken_promises(self, start: Callable[[], bool] | None = None) -> list[str]:
        """Start on the disk as it is, and say what does not hold."""
        broken = self._lost()
        served = self.vault.contents()
        if served.database != self.old.database:
            broken += [
                f"lets in: {way_in}, before the retry"
                for way_in in sorted(self.vault.ways_in())
            ]
            if served.database != self.new.database:
                broken.append("serves a database of neither side")
        try:
            held = (start or self.start_again)()
        except Exception as refusal:
            return [*broken, f"cannot finish: {refusal!r}"]
        settled = self.vault.contents()
        if held:
            expected = self.new
            if self.vault.outcome() != "restore.complete":
                broken.append(f"reported as {self.vault.outcome()}")
        else:
            expected = self.new if served == self.new else self.old
        broken += self._differences(expected, settled)
        broken += self._lost()
        broken += [f"left behind {name}" for name in sorted(self.vault.leftovers())]
        if held:
            broken += [f"still reserves {claim}" for claim in self.vault.claims()]
        broken += [
            f"unproven receipt {name}"
            for name in sorted(self.vault.unproven_receipts())
        ]
        settled_image = self.vault.image()
        if self.start_again():
            broken.append("the next start holds maintenance again")
        if self.vault.image() != settled_image:
            broken.append("the next start changed the vault")
        return broken

    def _lost(self) -> list[str]:
        return [f"lost {name}" for name in sorted(self.vault.lost_files())]

    @staticmethod
    def _differences(expected: Installation, found: Installation) -> list[str]:
        return [
            f"mixed {part}"
            for part in ("database", "blobs", "telemetry")
            if getattr(expected, part) != getattr(found, part)
        ]


def _walk(
    restores: _Restores, known: Collection[DiskImage] = ()
) -> dict[tuple[int, ...], list[str]]:
    """Recover from every reachable image that is not known. Returns what broke."""
    reached = set(known)
    pending: deque[tuple[tuple[int, ...], DiskImage]] = deque()

    def add(before: tuple[int, ...], images: list[DiskImage]) -> None:
        for step, image in enumerate(images):
            if image not in reached:
                reached.add(image)
                pending.append(((*before, step), image))

    add((), restores.images)
    broken: dict[tuple[int, ...], list[str]] = {}
    while pending:
        interruptions, image = pending.popleft()
        restores.interrupt(interruptions)
        problems = [] if restores.vault.image() == image else ["unexpected image"]
        passed: list[DiskImage] = []
        problems += restores.broken_promises(partial(restores.start_again, passed))
        add(interruptions, passed)
        if problems:
            broken[interruptions] = problems
    return broken


class TestDurableSteps:
    @pytest.mark.parametrize(
        ("die_before", "expected"),
        [
            pytest.param(None, b"blob", id="flushed"),
            pytest.param(0, b"", id="interrupted"),
        ],
    )
    def test_keeps_the_staging_descriptor_open(
        self, tmp_path: Path, die_before: int | None, expected: bytes
    ) -> None:
        steps = DurableSteps(tmp_path, die_before=die_before)
        with (tmp_path / "staged").open("w+b", buffering=0) as owner:
            with (
                steps.watch(),
                suppress(ProcessDied),
                os.fdopen(owner.fileno(), "wb", closefd=False) as staged,
            ):
                staged.write(b"blob")

            assert steps.dead is (die_before is not None)
            owner.seek(0)
            assert owner.read() == expected


class TestInterruptedRestore:
    def test_every_disk_a_death_leaves_recovers(self, backup_env: BackupEnv) -> None:
        restores = _Restores(a_vault_with_a_past(backup_env, Past.BLOBS_LOST))
        distinct = restores.distinct()
        broken = {}

        for step in distinct.values():
            restores.interrupt((step,))
            if problems := restores.broken_promises():
                broken[f"{step} {restores.names[step]}"] = problems

        assert broken == {}
        assert {
            image.journal[-1].split()[0] for image in distinct if image.journal
        } == {
            "empty",
            "cut",
            "started",
            "intent",
            "published",
            "database_swap_intent",
            "database_active",
            "complete",
        }

    def test_a_retry_that_dies_too_recovers(self, backup_env: BackupEnv) -> None:
        """The first death is right before the database changes sides.

        A sound retry repeats images the first run already had, which the test above
        recovers from, so few are new.
        """
        restores = _Restores(a_vault_with_a_past(backup_env, Past.BLOBS_LOST))
        swap = restores.images[restores.step("sqlite backup of")]

        broken = _walk(restores, known=set(restores.images) - {swap})

        assert broken == {}

    @pytest.mark.slow
    @pytest.mark.parametrize("past", list(Past))
    def test_every_disk_any_number_of_deaths_leave_recovers(
        self, backup_env: BackupEnv, past: Past
    ) -> None:
        restores = _Restores(a_vault_with_a_past(backup_env, past))

        assert _walk(restores) == {}

    @pytest.mark.slow
    @pytest.mark.parametrize("past", list(Past))
    def test_every_single_step_recovers(
        self, backup_env: BackupEnv, past: Past
    ) -> None:
        """The walk trusts that equal images recover alike. This does not."""
        restores = _Restores(a_vault_with_a_past(backup_env, past))
        broken = {}

        for step, name in enumerate(restores.names):
            restores.interrupt((step,))
            if problems := restores.broken_promises():
                broken[f"{step} {name}"] = problems

        assert broken == {}

    @pytest.mark.slow
    @pytest.mark.parametrize(
        "place",
        [
            "create backups/.restore-",
            "finish write backups/.restore-",
            "link files/",
            "unlink files/",
            "sqlite backup of",
            "commit analytics.duckdb",
            "unlink backups/.restore-",
        ],
    )
    def test_a_killed_process_leaves_the_same_disk(
        self, backup_env: BackupEnv, place: str
    ) -> None:
        """The other tests only pretend to die. Here ``os._exit`` ends a process."""
        restores = _Restores(
            a_vault_with_a_past(
                backup_env, Past.BLOBS_LOST, first_start=restore_process.first_start
            )
        )
        vault = restores.vault
        step = restores.step(place)
        restores.interrupt((step,))
        pretended = vault.image()
        vault.rewind()

        assert restore_process.die_restoring(vault, step) == restore_process.DIED
        killed = vault.image()
        problems = restores.broken_promises(lambda: restore_process.start(vault))

        assert killed == pretended
        assert problems == []

    def test_each_change_waits_for_a_durable_record(
        self, backup_env: BackupEnv
    ) -> None:
        """A dead process keeps its unsynced writes. A power cut does not."""
        restores = _Restores(a_vault_with_a_past(backup_env, Past.BLOBS_LOST))
        recorded = {
            change: restores.images[restores.step(change)].journal[-1].split()[0]
            for change in (
                "link files/",
                "sqlite backup of",
                "commit analytics.duckdb",
                "unlink backups/.restore-",
            )
        }
        unsynced: set[str] = set()
        exposed = {}

        for name in restores.names:
            action, _, path = name.rpartition(" ")
            if path.startswith("backups/.printstash-restore-"):
                if action == "sqlite backup of":
                    exposed[name] = set(unsynced)
                continue
            if action == "fsync":
                unsynced.discard(path)
                continue
            if action in {"link", "unlink"} or path == "analytics.duckdb":
                exposed[name] = set(unsynced) - {str(Path(path).parent)}
            if action in {"create", "write", "finish write"}:
                unsynced.add(path)
            if action in {"create", "link", "unlink", "rename"}:
                unsynced.add(str(Path(path).parent))

        assert recorded == {
            "link files/": "intent",
            "sqlite backup of": "database_swap_intent",
            "commit analytics.duckdb": "database_active",
            "unlink backups/.restore-": "complete",
        }
        assert len(exposed) >= len(recorded)
        assert {name: paths for name, paths in exposed.items() if paths} == {}


class TestFullDiskDuringRestore:
    def test_a_retry_finishes_after_no_room_for_a_record(
        self, backup_env: BackupEnv
    ) -> None:
        """Every record, half written or not synced, each store, and the last steps."""
        restores = _Restores(a_vault_with_a_past(backup_env, Past.BLOBS_LOST))
        stores = {
            restores.step(place)
            for place in ("link files/", "sqlite backup of", "commit analytics.duckdb")
        }
        records = {
            step
            for step, name in enumerate(restores.names)
            if name.startswith(
                ("finish write backups/.restore-", "fsync backups/.restore-")
            )
        }
        end = restores.step("unlink backups/.restore-")
        assert len(records) == 2 * len(restores.images[end].journal)
        last = {
            step
            for step, name in enumerate(restores.names)
            if step > end and FullDisk.needs_room(name)
        }

        assert (
            _broken_by_a_full_disk(
                restores,
                stores | records | last,
                stays_full=False,
                retry=restores.retry,
            )
            == {}
        )

    @pytest.mark.slow
    @pytest.mark.parametrize("past", list(Past))
    @pytest.mark.parametrize("stays_full", [False, True], ids=["once", "until-retry"])
    @pytest.mark.parametrize("restarted", [False, True], ids=["running", "restarted"])
    def test_a_retry_finishes_after_no_room_anywhere(
        self, backup_env: BackupEnv, past: Past, stays_full: bool, restarted: bool
    ) -> None:
        restores = _Restores(a_vault_with_a_past(backup_env, past))
        steps = {
            step
            for step, name in enumerate(restores.names)
            if FullDisk.needs_room(name)
        }

        broken = _broken_by_a_full_disk(
            restores,
            steps,
            stays_full=stays_full,
            retry=restores.restart_before_the_retry if restarted else restores.retry,
        )

        print(f"{len(steps)} of {len(restores.names)} steps need room")
        assert broken == {}

    @pytest.mark.slow
    @pytest.mark.parametrize("stays_full", [False, True], ids=["once", "until-retry"])
    @pytest.mark.parametrize(
        "place",
        ["link files/", "sqlite backup of", "commit analytics.duckdb"],
        ids=["creating", "swapping", "swapped"],
    )
    def test_a_retry_without_room_can_be_retried(
        self, backup_env: BackupEnv, place: str, stays_full: bool
    ) -> None:
        """The first attempt failed at this place, and room runs out again."""
        restores = _Restores(a_vault_with_a_past(backup_env, Past.BLOBS_LOST))
        first = restores.step(place)
        if place == "link files/":
            first = next(
                step
                for step, name in enumerate(restores.names)
                if step > first and name.startswith("finish write backups/.restore-")
            )
        restores.run_out_of_room(first, stays_full=False)
        names, _ = restores.traced(restores.vault.restore)
        broken = {}

        for step, name in enumerate(names):
            if not FullDisk.needs_room(name):
                continue
            restores.run_out_of_room(first, stays_full=False)
            restores.restore_without_room(step, names, stays_full=stays_full)
            if problems := restores.broken_promises(restores.retry):
                broken[f"{step} {name}"] = problems

        print(f"{sum(map(FullDisk.needs_room, names))} steps of the retry need room")
        assert broken == {}


class TestSwapReportedAsFailed:
    """SQLite replaces the database and then reports an error."""

    @pytest.fixture
    def restores(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> _Restores:
        replace_database = snapshot.restore_database_from_path

        def fail_after_replacing(source: Path) -> None:
            replace_database(source)
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(
            snapshot, "restore_database_from_path", fail_after_replacing
        )
        return _Restores(a_vault_with_a_past(backup_env, Past.BLOBS_LOST))

    def test_every_disk_a_death_leaves_recovers(self, restores: _Restores) -> None:
        broken = {}

        for step in restores.distinct().values():
            restores.interrupt((step,))
            if problems := restores.broken_promises():
                broken[f"{step} {restores.names[step]}"] = problems

        assert broken == {}

    def test_the_journal_acknowledges_the_swap(self, restores: _Restores) -> None:
        finished = restores.images[restores.step("unlink backups/.restore-")]

        assert [record.split()[0] for record in finished.journal[-3:]] == [
            "database_swap_intent",
            "database_active",
            "complete",
        ]


class TestJournalWithoutItsAcknowledgement:
    """Up to 0.17.1 a swap reported as failed was never acknowledged."""

    @staticmethod
    def _forget_the_acknowledgement(vault: RestorableVault) -> None:
        journal = vault.env.backup_dir / f".restore-{vault.backup_id}.journal"
        journal.write_bytes(
            b"".join(
                record
                for record in journal.read_bytes().splitlines(keepends=True)
                if b'"event": "database_active"' not in record
            )
        )

    def test_a_retry_finishes_it_from_every_cut(self, backup_env: BackupEnv) -> None:
        restores = _Restores(a_vault_with_a_past(backup_env, Past.BLOBS_LOST))
        vault = restores.vault
        finished = restores.step("unlink backups/.restore-")

        def leave_the_old_journal() -> None:
            restores.interrupt((finished,))
            self._forget_the_acknowledgement(vault)

        leave_the_old_journal()
        names, _ = restores.traced(vault.recover)
        broken = {}
        for step, name in enumerate(names):
            leave_the_old_journal()
            with pytest.raises(ProcessDied):
                vault.recover(DurableSteps(vault.env.root, die_before=step))
            if problems := restores.broken_promises():
                broken[f"{step} {name}"] = problems

        assert broken == {}

    def test_it_is_refused_while_the_old_database_is_in_place(
        self, backup_env: BackupEnv
    ) -> None:
        """Only the marker in the live database proves that the restore ended."""
        restores = _Restores(a_vault_with_a_past(backup_env, Past.BLOBS_LOST))
        vault = restores.vault
        restores.interrupt((restores.step("sqlite backup of"),))
        journal = vault.env.backup_dir / f".restore-{vault.backup_id}.journal"
        intent = json.loads(journal.read_bytes().splitlines()[-1])
        with journal.open("a") as records:
            records.write(json.dumps({**intent, "event": "complete"}) + "\n")
        left = vault.contents()

        with pytest.raises(
            maintenance.RestoreConflictError, match="restore_database_state_unknown"
        ):
            vault.recover()

        assert maintenance.restore_in_progress()
        assert vault.contents() == left
        assert left.database == restores.old.database
        assert journal.exists()


def _actions(names: list[str]) -> list[str]:
    """The steps without their paths, some of which are random."""
    return [name.rpartition(" ")[0] for name in names]


def _broken_by_a_full_disk(
    restores: _Restores,
    steps: Collection[int],
    *,
    stays_full: bool,
    retry: Callable[[], bool],
) -> dict[str, list[str]]:
    broken = {}
    for step in sorted(steps):
        restores.run_out_of_room(step, stays_full=stays_full)
        if problems := restores.broken_promises(retry):
            broken[f"{step} {restores.names[step]}"] = problems
    return broken


class TestAppendRestoreJournal:
    def test_recovers_from_a_record_the_process_did_not_finish(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        command.stamp(_alembic_config(f"sqlite:///{backup_env.db_file}"), "head")
        _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = creation.create_backup().id
        Path(key).unlink()

        def die(_path: Path) -> None:
            raise KeyboardInterrupt

        with monkeypatch.context() as dying:
            dying.setattr(snapshot, "restore_database_from_path", die)
            with pytest.raises(KeyboardInterrupt):
                restore.restore_backup(backup_id)
        journal = backup_env.backup_dir / f".restore-{backup_id}.journal"
        journal.write_bytes(journal.read_bytes()[:-40])
        maintenance.reset_for_tests()

        assert recovery.inspect_restore_recovery() is True
        restore.restore_backup(backup_id)

        assert not journal.exists()
        assert not maintenance.restore_in_progress()
        assert read_model_names(backup_env) == ["Bracket"]
        assert Path(key).read_bytes() == b"solid"

    @pytest.mark.parametrize("length", [10, 10_000], ids=["short", "long"])
    def test_a_failed_append_shares_its_line_with_no_other(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, length: int
    ) -> None:
        """A running restore goes on after a failure, to record what it took back."""
        journal = tmp_path / ".restore-running.journal"
        restore_journal._append_restore_journal(journal, {"event": "started"})
        write = os.write

        def no_room(fd: int, data: bytes) -> int:
            write(fd, data[:-5])
            raise OSError(errno.ENOSPC, "No space left on device")

        with monkeypatch.context() as full:
            full.setattr(os, "write", no_room)
            with pytest.raises(OSError, match="No space left"):
                restore_journal._append_restore_journal(
                    journal, {"event": "published", "key": "k" * length}
                )
        restore_journal._append_restore_journal(journal, {"event": "retracted"})

        assert journal.read_text().splitlines() == [
            '{"event": "started"}',
            '{"event": "retracted"}',
        ]

    def test_a_record_without_its_newline_is_kept(self, tmp_path: Path) -> None:
        journal = tmp_path / ".restore-whole.journal"
        journal.write_bytes(b'{"event": "started"}')

        restore_journal._append_restore_journal(journal, {"event": "complete"})

        assert journal.read_text().splitlines() == [
            '{"event": "started"}',
            '{"event": "complete"}',
        ]
