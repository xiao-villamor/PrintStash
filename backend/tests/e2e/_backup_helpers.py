"""Set up an isolated backup-recovery app through its public API."""


async def setup_and_login(api, tmp_path) -> dict[str, str]:
    r = await api.post(
        "/api/v1/setup",
        json={
            "username": "owner",
            "password": "Password123",
            "storage_backend": "local",
            "data_dir": str(tmp_path / "files"),
            "thumb_dir": str(tmp_path / "thumbs"),
        },
    )
    assert r.status_code == 201, r.text
    from app.modules.storage.storage_backend.runtime import init_backend

    init_backend()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def sign_in(api, username: str = "owner") -> dict[str, str]:
    """A restore closes every session, so its operator signs in again."""
    r = await api.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "Password123"},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
