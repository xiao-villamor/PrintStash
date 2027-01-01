"""Public docs are deliberate; private work records stay out of Git.

Ignore rules must exclude new reports by default while keeping reviewed public
guides available. Inspect the index too so force-adding a private file fails CI.
Claude Code and Codex must resolve the same project guide and skills.
"""

from __future__ import annotations

import re
import subprocess
from urllib.parse import unquote, urlsplit

import pytest

from tests.paths import REPO_ROOT


class TestPublicDocumentation:
    @pytest.mark.parametrize(
        ("alias", "source"),
        [
            pytest.param("CLAUDE.md", "AGENTS.md", id="guide"),
            pytest.param(".claude/skills", ".agents/skills", id="skills"),
        ],
    )
    def test_agent_guidance_has_one_source(self, alias: str, source: str) -> None:
        assert (REPO_ROOT / alias).samefile(REPO_ROOT / source)

    def test_app_map_links_target_tracked_files(self) -> None:
        markdown = (REPO_ROOT / "APP-MAP.md").read_text(encoding="utf-8")
        # The map uses inline links relative to the repository root.
        targets = set()
        for href in re.findall(r"\]\(([^)\s]+)\)", markdown):
            link = urlsplit(href)
            if not link.scheme and not link.netloc and link.path:
                targets.add(unquote(link.path).removeprefix("./"))

        assert targets, "APP-MAP.md has no local file links"
        tracked = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=REPO_ROOT, text=True
        ).split("\0")
        missing = targets.difference(tracked)
        assert not missing, (
            f"Untracked or missing APP-MAP.md targets: {sorted(missing)}"
        )

    @pytest.mark.parametrize(
        "path",
        [
            "docs/deployment.md",
            "docs/README.md",
            "docs/disaster-recovery.md",
            "docs/provider-support.md",
        ],
        ids=["operator-guide", "guide-index", "recovery-guide", "compatibility-guide"],
    )
    def test_public_guides_are_trackable(self, path: str) -> None:
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "--", path],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 1, result.stdout + result.stderr

    @pytest.mark.parametrize(
        "path",
        [
            ".agents/preferences.local.md",
            "reports/private-notes.md",
            "browser-extension/STORE-VALIDATION.md",
            "docs/internal/notes.md",
            "docs/library-startup-audit.md",
            "docs/frontend-m11-performance.md",
            "docs/frontend-architecture/plan.md",
            "docs/benchmarks/new-run/samples.json",
            "docs/adr/0099-pilot/results.csv",
            "docs/testing/new-feature.md",
            "docs/new-document.md",
            "docs/architecture/new-document.md",
            "docs/architecture/backend.md",
            "docs/adr/0008-job-engine.md",
            "docs/release-validation.md",
            "docs/mesh-pipeline-benchmarks.md",
            "docs/artifact-cache-design.md",
        ],
        ids=[
            "agent-preferences",
            "private-notes",
            "extension-validation",
            "internal-notes",
            "audit",
            "performance",
            "plan",
            "benchmark-data",
            "pilot-data",
            "validation",
            "new-document",
            "nested-document",
            "removed-architecture",
            "removed-decision",
            "removed-release-process",
            "removed-benchmark",
            "removed-design",
        ],
    )
    def test_private_documents_are_ignored(self, path: str) -> None:
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "--", path],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip() == path

    def test_private_documents_are_absent_from_index(self) -> None:
        result = subprocess.run(
            [
                "git",
                "ls-files",
                "--cached",
                "--ignored",
                "--exclude-per-directory=.gitignore",
                "--",
                ".agents/preferences.local.md",
                "docs",
                "reports",
                "browser-extension",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )

        assert result.stdout == "", (
            "Remove private documents from the index and keep local copies:\n"
            + result.stdout
        )
