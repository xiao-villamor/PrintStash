"""The one version of Obico's detection model that PrintStash runs.

Obico publishes the weights under AGPL-3.0 at
https://github.com/TheSpaghettiDetective/obico-server/releases/tag/ml-models-2026-11-23.
PrintStash does not ship, mirror or modify them: an installation that wants
them downloads this exact file from Obico.
"""

from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from app.core.config import settings


@dataclass(frozen=True, slots=True)
class ModelRelease:
    filename: str
    size: int
    sha256: str
    url: str
    page: str

    @property
    def path(self) -> Path:
        return Path(settings.failure_model_dir) / self.filename

    @property
    def installed(self) -> bool:
        try:
            return self.path.stat().st_size == self.size
        except OSError:
            return False


RELEASE = ModelRelease(
    filename="model-weights-5a6b1be1fa.onnx",
    size=202_223_918,
    sha256="0a6ebd8e30dbf6a450c50f9c0a5406f04ba7eb1c99fd5996e888c78bb383b9aa",
    url=(
        "https://github.com/TheSpaghettiDetective/obico-server/releases/download/"
        "ml-models-2026-11-23/model-weights-5a6b1be1fa.onnx"
    ),
    page=(
        "https://github.com/TheSpaghettiDetective/obico-server/releases/tag/"
        "ml-models-2026-11-23"
    ),
)


def current() -> ModelRelease:
    return RELEASE


def available() -> bool:
    """Whether this image can run a model at all. The lite image cannot."""
    return all(
        find_spec(name) is not None for name in ("onnxruntime", "app.modules.inference")
    )
