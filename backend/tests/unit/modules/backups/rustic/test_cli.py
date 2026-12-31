"""Unsafe repository bindings and snapshot selections never reach Rustic.

A local ``post-create-command`` option runs a shell command, and an abbreviated
ID such as ``latest`` selects whatever is newest. Both must fail as values.
"""

from __future__ import annotations

import pytest

from app.modules.backups.rustic.cli import Repository, Rustic, RusticError

PASSWORD = "not-a-real-password"
S3_OPTIONS = {
    "bucket": "backups",
    "root": "printstash/main",
    "access_key_id": "fake-access",
    "secret_access_key": "fake-secret",
    "disable_config_load": "true",
    "disable_ec2_metadata": "true",
}


class TestRepository:
    def test_hides_secrets_in_its_representation(self) -> None:
        repository = Repository("opendal:s3", PASSWORD, S3_OPTIONS)

        shown = repr(repository)

        assert PASSWORD not in shown
        assert "fake-secret" not in shown

    @pytest.mark.parametrize(
        ("location", "password", "options", "code"),
        [
            pytest.param(
                "repos/main", PASSWORD, {}, "rustic_location_invalid", id="relative"
            ),
            pytest.param(
                "/repos/../etc", PASSWORD, {}, "rustic_location_invalid", id="parent"
            ),
            pytest.param(
                "/repos/a\nb", PASSWORD, {}, "rustic_location_invalid", id="newline"
            ),
            pytest.param(
                "opendal:sftp", PASSWORD, {}, "rustic_location_invalid", id="service"
            ),
            pytest.param(
                "/repos/main",
                PASSWORD,
                {"post-create-command": "id"},
                "rustic_options_invalid",
                id="local-command",
            ),
            pytest.param("/repos/main", "", {}, "rustic_password_invalid", id="empty"),
            pytest.param(
                "/repos/main",
                "first\nsecond",
                {},
                "rustic_password_invalid",
                id="password-newline",
            ),
            pytest.param(
                "opendal:s3",
                PASSWORD,
                {**S3_OPTIONS, "role_arn": "arn:aws:iam::1:role/x"},
                "rustic_options_invalid",
                id="unknown-option",
            ),
            pytest.param(
                "opendal:s3",
                PASSWORD,
                {**S3_OPTIONS, "disable_ec2_metadata": "false"},
                "rustic_options_invalid",
                id="metadata-lookup",
            ),
            pytest.param(
                "opendal:s3",
                PASSWORD,
                {**S3_OPTIONS, "disable_config_load": "false"},
                "rustic_options_invalid",
                id="ambient-config",
            ),
            pytest.param(
                "opendal:s3",
                PASSWORD,
                {"bucket": "backups"},
                "rustic_options_invalid",
                id="missing-option",
            ),
            pytest.param(
                "opendal:s3",
                PASSWORD,
                {**S3_OPTIONS, "root": "/"},
                "rustic_location_invalid",
                id="whole-bucket",
            ),
            pytest.param(
                "opendal:s3",
                PASSWORD,
                {**S3_OPTIONS, "region": 'x"\n[global]'},
                "rustic_options_invalid",
                id="profile-injection",
            ),
        ],
    )
    def test_refuses_unsafe_bindings(
        self, location: str, password: str, options: dict[str, str], code: str
    ) -> None:
        with pytest.raises(RusticError) as refused:
            Repository(location, password, options)

        assert refused.value.code == code


class TestManifest:
    @pytest.mark.parametrize(
        "snapshot_id",
        [
            pytest.param("latest", id="latest"),
            pytest.param("a" * 63, id="short"),
            pytest.param("a" * 65, id="long"),
            pytest.param("A" * 64, id="upper-case"),
            pytest.param("a" * 64 + "\n", id="trailing-newline"),
            pytest.param("--help", id="option"),
        ],
    )
    def test_refuses_anything_but_a_full_snapshot_id(self, snapshot_id: str) -> None:
        repository = Repository("/repos/main", PASSWORD, {})

        with pytest.raises(RusticError) as refused:
            Rustic().manifest(repository, snapshot_id)

        assert refused.value.code == "rustic_snapshot_id_invalid"


class TestForget:
    def test_refuses_an_empty_selection(self) -> None:
        repository = Repository("/repos/main", PASSWORD, {})

        with pytest.raises(RusticError) as refused:
            Rustic().forget(repository, ())

        assert refused.value.code == "rustic_snapshot_required"


class TestBackup:
    @pytest.mark.parametrize(
        "tag",
        [
            pytest.param("run:1,manual", id="comma"),
            pytest.param("", id="empty"),
            pytest.param("run 1", id="space"),
            pytest.param("-x", id="option"),
            pytest.param("a" * 201, id="over-limit"),
        ],
    )
    def test_refuses_an_unsafe_tag(self, tag: str, tmp_path) -> None:
        repository = Repository("/repos/main", PASSWORD, {})

        with pytest.raises(RusticError) as refused:
            Rustic().backup(repository, tmp_path, ("run:1", tag))

        assert refused.value.code == "rustic_tag_invalid"

    def test_refuses_a_missing_source(self, tmp_path) -> None:
        repository = Repository("/repos/main", PASSWORD, {})

        with pytest.raises(RusticError) as refused:
            Rustic().backup(repository, tmp_path / "gone", ("run:1",))

        assert refused.value.code == "rustic_source_invalid"
