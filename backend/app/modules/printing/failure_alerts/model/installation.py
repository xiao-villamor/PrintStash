"""Bring the model's file from Obico to this installation, or take it away.

A file already in the model's folder is used when it is the right one, so an
installation without internet access can be given it by hand.
"""

import errno
import hashlib
import os
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import httpx
from printstash_core.inference import EmbeddingError

from app.core.errors import ErrorKind, OperationError
from app.db.session import SessionFactory
from app.modules.printing.failure_alerts.model import release
from app.modules.printing.failure_alerts.model.release import ModelRelease
from app.modules.storage.capacity import CapacityManager, CapacityResource
from app.schemas.failure_alerts import ModelInstallProblem

DOWNLOAD_HOSTS = frozenset({"github.com", "release-assets.githubusercontent.com"})
READ_TIMEOUT_S = 30.0
_PARTIAL = ".part"
_WRONG_FILE = {
    "embedding_asset_digest_mismatch",
    "embedding_download_size_invalid",
    "embedding_download_encoding_invalid",
}


class InstallError(Exception):
    def __init__(self, problem: ModelInstallProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


class InstallCancelled(Exception):
    """The administrator stopped the download."""


def _intact(model: ModelRelease) -> bool:
    if not model.installed:
        return False
    with model.path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == model.sha256


def _discard_partials(directory: Path) -> None:
    for path in directory.glob(f"*{_PARTIAL}"):
        path.unlink(missing_ok=True)


def _fetch(
    model: ModelRelease,
    destination: Path,
    *,
    check: Callable[[], None],
    progress: Callable[[int], None],
) -> None:
    from app.modules.inference.http_runtime import private_http
    from app.modules.inference.model_acquisition import DownloadPolicy, fetch
    from app.modules.inference.model_registry import DownloadAsset

    asset = DownloadAsset(model.filename, model.url, model.size, model.sha256)
    with (
        private_http(),
        httpx.Client(
            timeout=READ_TIMEOUT_S, trust_env=False, follow_redirects=False
        ) as client,
    ):
        fetch(
            client,
            DownloadPolicy(hosts=DOWNLOAD_HOSTS),
            model.url,
            asset,
            destination,
            check,
            progress,
        )


def _problem_of(error: Exception) -> ModelInstallProblem:
    match error:
        case OperationError(kind=ErrorKind.CAPACITY):
            return ModelInstallProblem.NO_SPACE
        case OSError(errno=errno.ENOSPC | errno.EDQUOT):
            return ModelInstallProblem.NO_SPACE
        case EmbeddingError(code=code) if code in _WRONG_FILE:
            return ModelInstallProblem.WRONG_FILE
        case _:
            return ModelInstallProblem.DOWNLOAD_FAILED


def install(
    sessions: SessionFactory,
    *,
    cancelled: Callable[[], bool],
    progress: Callable[[int], None],
) -> None:
    """Leave the verified file in place, or raise and leave nothing new."""
    model = release.current()

    def check() -> None:
        if cancelled():
            raise InstallCancelled

    directory = model.path.parent
    partial = directory / f"{uuid4().hex}{_PARTIAL}"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        _discard_partials(directory)
        if _intact(model):
            return
        space = CapacityManager(sessions).reserve(
            "failure-model:" + uuid4().hex,
            [
                CapacityResource.for_path(
                    directory, model.size, role="failure detection model"
                )
            ],
        )
        try:
            _fetch(model, partial, check=check, progress=progress)
            partial.replace(model.path)
        finally:
            space.release()
            partial.unlink(missing_ok=True)
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except (OperationError, EmbeddingError, httpx.HTTPError, OSError) as error:
        raise InstallError(_problem_of(error)) from None


def remove() -> None:
    release.current().path.unlink(missing_ok=True)
