"""Restoring a backup never lets back in what was shut out after it was taken.

One vault over the public API: two keys and two share links are handed out, a
backup is taken, one of each is revoked, and the backup is restored.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from sqlmodel import Session

from tests.e2e._backup_helpers import setup_and_login, sign_in
from tests.e2e._jobs import create_backup
from tests.factories import build_model

Reach = Callable[[str], Awaitable[int]]


@pytest.fixture
def reach_with_key(api) -> Reach:
    async def reach(key: str) -> int:
        response = await api.post(
            "/api/v1/auth/login", json={"username": "owner", "api_key": key}
        )
        return response.status_code

    return reach


@pytest.fixture
def reach_share(api) -> Reach:
    async def reach(token: str) -> int:
        return (await api.get(f"/api/v1/share/{token}")).status_code

    return reach


async def _created(api, path: str, headers: dict[str, str], payload: dict) -> dict:
    response = await api.post(path, headers=headers, json=payload)
    assert response.is_success, response.text
    return response.json()


class TestRestoredAccess:
    @pytest.mark.critical
    @pytest.mark.asyncio
    async def test_lets_in_only_what_still_worked(
        self,
        api,
        tmp_path: Path,
        e2e_db: Session,
        reach_with_key: Reach,
        reach_share: Reach,
    ) -> None:
        before = await setup_and_login(api, tmp_path)
        model_id = build_model(e2e_db, name="Widget").id
        keys = [
            await _created(api, "/api/v1/auth/api-keys", before, {"name": name})
            for name in ("kept", "revoked")
        ]
        shares = [
            await _created(
                api,
                f"/api/v1/models/{model_id}/shares",
                before,
                {"expires_in_days": 7, "allow_download": True},
            )
            for _ in range(2)
        ]
        backup_id = (await create_backup(api, before))["backup_id"]
        for path in (
            f"/api/v1/auth/api-keys/{keys[1]['id']}",
            f"/api/v1/shares/{shares[1]['id']}",
        ):
            assert (await api.delete(path, headers=before)).is_success
        e2e_db.close()

        restored = await api.post(
            f"/api/v1/backups/{backup_id}/restore", headers=before
        )

        assert restored.status_code == 200, restored.text
        api.cookies.clear()
        old_session = await api.get("/api/v1/auth/me", headers=before)
        assert old_session.status_code == 401
        assert [await reach_with_key(key["api_key"]) for key in keys] == [200, 401]
        assert [await reach_share(share["token"]) for share in shares] == [200, 404]
        after = await sign_in(api)
        me = await api.get("/api/v1/auth/me", headers=after)
        assert me.json()["username"] == "owner"
