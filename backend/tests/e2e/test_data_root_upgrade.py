"""A library v0.12.1 really wrote survives the upgrade to this version.

The migration tests build old rows with factories, so none of them meets a data
root an old release left behind: its schema, its paths and its files together.
This flow takes one, upgrades it the way a container start does and compares
what the API serves with what v0.12.1 served. Red means a self-hoster who
upgrades today loses or cannot reach something. The expected values belong to
v0.12.1: fix the upgrade, not ``served.json``.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.e2e import _released_v0121 as released
from tests.factories import content

SERVED = released.served_by_v0121()
HALFWAY_TABLE = "model_covers"
KEEP_TRASH_DAYS = "36500"


@dataclass(frozen=True)
class Upgrade:
    """What an operator observes from the first start to the first new upload."""

    library: dict[str, Any]
    members: dict[str, dict[str, list[str]]]
    write_state: str
    unconfirmed_roots: dict[str, str]
    refused_upload: dict[str, Any]
    write_state_once_confirmed: str
    before_second_migration: dict[str, str]
    after_second_migration: dict[str, str]
    write_state_after_restart: str
    accepted_upload: dict[str, Any]
    accepted_sha256: str
    artifacts_after_upload: dict[str, str]


def _installation(root: Path) -> released.Installation:
    """The default installation: one data volume and no other storage setting.

    The trash keeps its entries for as long as the fixture lives; with the
    default 30 days the trashed Model would expire by the calendar.
    """
    return released.Installation(
        root=root,
        settings={
            "VAULT_DATA_ROOT": str(root),
            "VAULT_TRASH_RETENTION_DAYS": KEEP_TRASH_DAYS,
        },
    )


def _migrate(installation: released.Installation) -> None:
    finished = installation.migrate()
    assert finished.returncode == 0, finished.stderr[-4000:]


def _write_state(api: httpx.Client, headers: dict[str, str]) -> str:
    return api.get("storage/write-state", headers=headers).json()["state"]


def _upload(api: httpx.Client, headers: dict[str, str], stl: bytes) -> dict[str, Any]:
    accepted = api.post(
        "ingest/model",
        headers=headers,
        files={"file": ("new.stl", stl)},
        data={"model_name": "Added after the upgrade"},
    )
    assert accepted.status_code == 202, accepted.text
    return released.finished_job(api, f"jobs/{accepted.json()['job_id']}", headers)


def _confirm_storage(api: httpx.Client, headers: dict[str, str]) -> None:
    config = api.get("config", headers=headers).json()
    for role, root in (("data", config["data_dir"]), ("thumb", config["thumb_dir"])):
        confirmed = api.post(
            "config/storage-roots/enroll",
            headers=headers,
            json={"role": role, "confirm": True, "expected_path": root},
        )
        assert confirmed.status_code == 200, confirmed.text


@pytest.fixture(scope="module")
def upgrade(tmp_path_factory: pytest.TempPathFactory) -> Upgrade:
    root = released.restore(tmp_path_factory.mktemp("upgrade") / "data")
    installation = _installation(root)
    stl = content.ascii_stl(triangles=3)

    _migrate(installation)
    with installation.serve() as api:
        owner = released.sign_in(api, released.OWNER)
        library = released.read_library(api)
        members = released.read_members(api, SERVED["members"])
        write_state = _write_state(api, owner)
        health = api.get("health", headers=owner).json()
        refused_upload = _upload(api, owner, stl)
        _confirm_storage(api, owner)
        write_state_once_confirmed = _write_state(api, owner)

    before_second_migration = released.contents(root)
    _migrate(installation)
    after_second_migration = released.contents(root)

    with installation.serve() as api:
        owner = released.sign_in(api, released.OWNER)
        write_state_after_restart = _write_state(api, owner)
        accepted_upload = _upload(api, owner, stl)
        accepted_sha256 = released.downloaded(
            api, f"files/{accepted_upload['file_id']}/download", owner
        )
        artifacts_after_upload = released.read_artifacts(api)

    return Upgrade(
        library=library,
        members=members,
        write_state=write_state,
        unconfirmed_roots=health["storage"]["diagnostics"]["root_bindings"],
        refused_upload=refused_upload,
        write_state_once_confirmed=write_state_once_confirmed,
        before_second_migration=before_second_migration,
        after_second_migration=after_second_migration,
        write_state_after_restart=write_state_after_restart,
        accepted_upload=accepted_upload,
        accepted_sha256=accepted_sha256,
        artifacts_after_upload=artifacts_after_upload,
    )


class TestUpgradeFromV0121:
    @pytest.mark.parametrize(
        "section", [name for name in SERVED["owner"] if name != "previews"]
    )
    def test_owner_finds_everything_v0121_served(
        self, upgrade: Upgrade, section: str
    ) -> None:
        expected = deepcopy(SERVED["owner"][section])
        utc_fields = {
            "revisions": ("uploaded_at",),
            "print_jobs": ("started_at", "finished_at"),
        }
        if section in utc_fields:
            for rows in expected.values():
                for row in rows:
                    for field in utc_fields[section]:
                        if row[field] is not None:
                            row[field] += "Z"
        assert upgrade.library[section] == expected

    def test_artifacts_keep_their_preview(self, upgrade: Upgrade) -> None:
        """Previews are prepared again after an upgrade, so their bytes may differ."""
        assert set(SERVED["owner"]["previews"]) <= set(upgrade.library["previews"])

    @pytest.mark.parametrize("username", list(SERVED["members"]))
    def test_member_reaches_only_what_v0121_allowed(
        self, upgrade: Upgrade, username: str
    ) -> None:
        assert upgrade.members[username] == SERVED["members"][username]

    def test_second_migration_changes_nothing(self, upgrade: Upgrade) -> None:
        assert upgrade.after_second_migration == upgrade.before_second_migration


class TestStorageAfterUpgrade:
    def test_reports_the_thumbnail_root_as_unconfirmed(self, upgrade: Upgrade) -> None:
        assert (upgrade.write_state, upgrade.unconfirmed_roots) == (
            "roots_unconfirmed",
            {"thumb": "binding_missing"},
        )

    def test_refuses_an_upload_until_confirmed(self, upgrade: Upgrade) -> None:
        assert (upgrade.refused_upload["state"], upgrade.refused_upload["error"]) == (
            "failed",
            "storage_write_unverified",
        )

    def test_confirmation_waits_for_a_restart(self, upgrade: Upgrade) -> None:
        assert upgrade.write_state_once_confirmed == "restart_pending"

    def test_accepts_an_upload_after_the_restart(self, upgrade: Upgrade) -> None:
        assert upgrade.write_state_after_restart == "ready"
        assert upgrade.accepted_upload["state"] == "completed"
        stl = content.ascii_stl(triangles=3)
        assert upgrade.accepted_sha256 == hashlib.sha256(stl).hexdigest()

    def test_new_upload_leaves_the_old_artifacts_intact(self, upgrade: Upgrade) -> None:
        old = SERVED["owner"]["artifact_sha256"]
        now = upgrade.artifacts_after_upload
        assert {name: now.get(name) for name in old} == old


class TestMigrationThatFailsHalfway:
    def test_leaves_every_stored_file_as_it_was(self, tmp_path: Path) -> None:
        """The database makes no such promise: a failed upgrade needs the backup."""
        root = released.restore(tmp_path / "data")
        with closing(sqlite3.connect(root / released.DATABASE)) as connection:
            connection.execute(f"CREATE TABLE {HALFWAY_TABLE} (id INTEGER)")
        before = released.stored_files(root)

        failed = _installation(root).migrate()

        assert failed.returncode != 0
        assert f"table {HALFWAY_TABLE} already exists" in failed.stderr
        assert released.stored_files(root) == before
