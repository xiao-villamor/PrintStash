"""Report a rendering failure instead of returning empty preview bytes."""

import pytest
from printstash_core.mesh.preview_profile import PreviewAppearance

from app.modules.media import preview_example


class TestRenderExample:
    def test_reports_an_unavailable_renderer(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(preview_example, "render_example_bracket", lambda: None)

        with pytest.raises(RuntimeError, match="^preview_example_unavailable$"):
            preview_example.render_example(PreviewAppearance())
