"""Only an administrator can narrow the local operator's slicing permissions.

The same selection must survive process restarts and protect discovery, jobs
and executable browser content. A failed operation cannot enable a provider.
"""

import json
import os

import pytest

from app.core.config import _overlay
from app.core.errors import OperationError
from app.core.security import DelegatedMCPIdentity, delegated_mcp_identity
from app.core.topology import try_lease
from app.modules.identity.auth import create_access_token
from app.modules.slicing import provider, registry
from tests.factories import build_user
from tests.factories.slicing import CONFIG, RUNNER
from tests.factories.slicing_browser import HOST, browser_bundle

_ROOT = "/api/v1/slicing"
_URL = f"{_ROOT}/settings"


@pytest.fixture(autouse=True)
def policy_file(tmp_path, monkeypatch):
    root = tmp_path / "policy"
    root.mkdir()
    monkeypatch.setitem(_overlay, "data_root", root)
    return root / ".slicing-policy.json"


@pytest.fixture
def configured(tmp_path, monkeypatch):
    entries = [
        {
            "id": name,
            "label": name.title(),
            "execution": mode,
            "runner": str(RUNNER),
            "config": str(CONFIG),
            "enabled": enabled,
        }
        for name, mode, enabled in (
            ("local", "server", True),
            ("desk", "desktop", True),
            ("blocked", "container", False),
        )
    ]
    path = tmp_path / "providers.json"
    path.write_text(json.dumps({"providers": entries}))
    monkeypatch.setitem(_overlay, "slicing_providers", str(path))
    browser_bundle(tmp_path, monkeypatch)
    return path


def _read(client, headers):
    response = client.get(_URL, headers=headers)
    assert response.status_code == 200, response.text
    return response


def _put(client, headers, name, enabled, *, tag=None):
    if tag is None:
        tag = _read(client, headers).headers["ETag"]
    return client.put(
        f"{_URL}/{name}",
        headers={**headers, "If-Match": tag},
        json={"enabled": enabled},
    )


def _active(client, headers):
    response = client.get(f"{_ROOT}/engines", headers=headers)
    assert response.status_code == 200, response.text
    return [engine["id"] for engine in response.json()["engines"]]


class TestSlicingSettings:
    def test_leaves_an_unprovisioned_installation_empty(
        self, client, auth_headers, policy_file
    ):
        response = _read(client, auth_headers)

        assert response.json()["engines"] == []
        assert response.headers["ETag"].startswith('"slicing-settings-e')
        assert "no-store" in response.headers["Cache-Control"]
        assert not policy_file.exists()

    def test_exposes_only_approved_metadata(self, client, auth_headers, configured):
        data = json.loads(configured.read_text())
        data["providers"][1]["runner"] = str(configured.parent / "offline")
        configured.write_text(json.dumps(data))

        response = _read(client, auth_headers)

        assert response.json()["engines"] == [
            {"id": "local", "label": "Local", "execution": "server", "enabled": True},
            {"id": "desk", "label": "Desk", "execution": "desktop", "enabled": True},
            {
                "id": "browser",
                "label": "Muon3D",
                "execution": "browser",
                "enabled": True,
            },
        ]
        assert str(configured.parent) not in response.text
        assert str(CONFIG) not in response.text
        assert str(RUNNER) not in response.text

    def test_changes_only_the_selected_provider(
        self, client, auth_headers, configured, policy_file
    ):
        before = configured.read_bytes()
        plan = provider.catalog("desk").identity
        snapshot = _read(client, auth_headers)

        changed = _put(
            client, auth_headers, "desk", False, tag=snapshot.headers["ETag"]
        )

        assert changed.status_code == 200
        assert changed.json()["edit_version"] == snapshot.json()["edit_version"] + 1
        assert changed.json()["engines"][1]["enabled"] is False
        assert _read(client, auth_headers).json() == changed.json()
        assert _active(client, auth_headers) == ["local", "browser"]
        assert (
            client.get(
                f"{_ROOT}/profiles?engine_id=desk", headers=auth_headers
            ).status_code
            == 404
        )
        with pytest.raises(OperationError, match="slicing_stale"):
            registry.assigned(plan)
        assert policy_file.stat().st_mode & 0o777 == 0o600
        assert "desk" in policy_file.read_text()
        assert str(RUNNER) not in policy_file.read_text()

        enabled = _put(client, auth_headers, "desk", True)

        assert enabled.status_code == 200
        assert _active(client, auth_headers) == ["local", "desk", "browser"]
        assert configured.read_bytes() == before

    def test_disables_legacy_execution(self, client, auth_headers):
        _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(CONFIG))
        plan = provider.catalog().identity

        disabled = _put(client, auth_headers, "orca", False)

        assert disabled.status_code == 200
        assert not provider.enabled()
        assert _active(client, auth_headers) == []
        with pytest.raises(OperationError, match="slicing_unavailable"):
            registry.assigned(plan)

    def test_disables_browser_delivery(self, client, auth_headers, configured):
        url = f"{_ROOT}/browser/runtime/{HOST}"
        assert client.get(url, headers=auth_headers).content == b"loader"

        disabled = _put(client, auth_headers, "browser", False)

        assert disabled.status_code == 200
        assert _active(client, auth_headers) == ["local", "desk"]
        assert client.get(url, headers=auth_headers).status_code == 404
        assert (
            client.get(
                f"{_ROOT}/profiles?engine_id=browser", headers=auth_headers
            ).status_code
            == 404
        )
        assert _put(client, auth_headers, "browser", True).status_code == 200
        assert client.get(url, headers=auth_headers).content == b"loader"

    @pytest.mark.parametrize("name", ["blocked", "unlisted", "orca"])
    def test_cannot_enable_operator_denied_entries(
        self, client, auth_headers, configured, policy_file, name
    ):
        response = _put(client, auth_headers, name, True)

        assert response.status_code == 404
        assert not policy_file.exists()

    @pytest.mark.parametrize(
        "body",
        [
            {"enabled": "true"},
            {"enabled": 1},
            {"enabled": False, "runner": "/bin/sh"},
            {"enabled": True, "config": "../private"},
            {"engine_id": "local"},
            {"enabled": None},
        ],
    )
    def test_accepts_only_boolean_switches(
        self, client, auth_headers, configured, policy_file, body
    ):
        tag = _read(client, auth_headers).headers["ETag"]
        response = client.put(
            f"{_URL}/desk", headers={**auth_headers, "If-Match": tag}, json=body
        )

        assert response.status_code == 422
        assert not policy_file.exists()

    @pytest.mark.parametrize("actor", ["anonymous", "member", "reader", "assistant"])
    def test_limits_policy_changes_to_human_administrators(
        self, client, auth_headers, configured, db_session, policy_file, actor
    ):
        tag = _read(client, auth_headers).headers["ETag"]
        owner = build_user(db_session, superuser=actor != "member")
        assert owner.id is not None
        token = create_access_token(
            owner.id, owner.username, scope="read" if actor == "reader" else "admin"
        )
        headers = (
            {}
            if actor in ("anonymous", "assistant")
            else {"Authorization": f"Bearer {token}"}
        )
        context = delegated_mcp_identity.set(
            DelegatedMCPIdentity(
                owner.id, owner.auth_version, 2**31, frozenset(), administration=True
            )
            if actor == "assistant"
            else None
        )
        try:
            response = _put(client, headers, "local", False, tag=tag)
            if actor != "reader":
                assert client.get(_URL, headers=headers).status_code in (401, 403)
        finally:
            delegated_mcp_identity.reset(context)

        assert response.status_code in (401, 403)
        if actor == "assistant":
            assert response.json()["detail"] == "mcp_permission_denied"
        assert not policy_file.exists()

    def test_requires_a_fresh_editing_base(self, client, auth_headers, configured):
        tag = _read(client, auth_headers).headers["ETag"]
        missing = client.put(
            f"{_URL}/desk", headers=auth_headers, json={"enabled": False}
        )
        assert missing.status_code == 428
        assert _put(client, auth_headers, "desk", False, tag=tag).status_code == 200
        assert _put(client, auth_headers, "desk", True, tag=tag).status_code == 412
        current = _read(client, auth_headers).headers["ETag"]
        data = json.loads(configured.read_text())
        data["providers"][1]["config"] = str(configured.parent / "different.json")
        configured.write_text(json.dumps(data))

        response = _put(client, auth_headers, "desk", True, tag=current)

        assert response.status_code == 412
        assert _active(client, auth_headers) == ["local", "browser"]

    @pytest.mark.parametrize(
        "problem", ["linked", "directory", "fifo", "damaged", "oversized"]
    )
    def test_fails_closed_when_local_policy_is_unsafe(
        self, client, auth_headers, configured, policy_file, problem
    ):
        tag = _read(client, auth_headers).headers["ETag"]
        if problem == "linked":
            policy_file.symlink_to(configured)
        elif problem == "directory":
            policy_file.mkdir()
        elif problem == "fifo":
            os.mkfifo(policy_file)
        else:
            policy_file.write_bytes(b"{" if problem == "damaged" else b" " * 65537)
        original = policy_file.lstat()

        for url in (
            _URL,
            f"{_ROOT}/engines",
            f"{_ROOT}/browser/runtime/{HOST}",
            f"{_ROOT}/profiles?engine_id=local",
        ):
            assert client.get(url, headers=auth_headers).status_code == 503
        assert _put(client, auth_headers, "desk", True, tag=tag).status_code == 503
        assert policy_file.lstat() == original

    def test_keeps_the_last_confirmed_policy_if_publication_fails(
        self, client, auth_headers, configured, policy_file, monkeypatch
    ):
        assert _put(client, auth_headers, "desk", False).status_code == 200
        before = policy_file.read_bytes()
        replace = os.replace

        def refuse(source, destination, **kwargs):
            if str(destination).endswith(policy_file.name):
                raise OSError("read-only volume")
            return replace(source, destination, **kwargs)

        monkeypatch.setattr(os, "replace", refuse)

        response = _put(client, auth_headers, "desk", True)

        assert response.status_code == 503
        assert policy_file.read_bytes() == before
        assert list(policy_file.parent.iterdir()) == [policy_file]
        assert _active(client, auth_headers) == ["local", "browser"]

    def test_serializes_mutations(self, client, auth_headers, configured, policy_file):
        tag = _read(client, auth_headers).headers["ETag"]
        lease = try_lease("slicing-policy")
        assert lease is not None
        with lease:
            response = _put(client, auth_headers, "desk", False, tag=tag)

        assert response.status_code == 429
        assert not policy_file.exists()
