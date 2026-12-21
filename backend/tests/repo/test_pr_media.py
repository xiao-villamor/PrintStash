"""Pull request media stays out of branches, keeps earlier files and refuses bad input."""

import importlib.util
import subprocess

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/pr_media.py"
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic"


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def media():
    spec = importlib.util.spec_from_file_location("pr_media", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checkout(tmp_path):
    subprocess.run(
        ["git", "init", "-q", "--bare", str(tmp_path / "remote.git")], check=True
    )
    repo = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    git(repo, "push", "-q", "origin", "main")
    return repo


@pytest.fixture
def capture(tmp_path):
    def write(name, content=PNG):
        path = tmp_path / name
        path.write_bytes(content)
        return path

    return write


class TestPublish:
    def test_media_is_stored_outside_branches(self, media, checkout, capture):
        commit = media.publish(checkout, "origin", 7, [capture("queue-held.png")])
        refs = git(checkout, "ls-remote", "origin").splitlines()
        assert f"{commit}\trefs/pr-media/7" in refs
        assert [ref for ref in refs if "refs/heads/" in ref and commit in ref] == []

    def test_checkout_is_untouched(self, media, checkout, capture):
        before = git(checkout, "rev-parse", "HEAD")
        media.publish(checkout, "origin", 7, [capture("queue-held.png")])
        assert (
            git(checkout, "rev-parse", "HEAD"),
            git(checkout, "status", "--short"),
        ) == (
            before,
            "",
        )

    def test_later_publication_keeps_earlier_files(self, media, checkout, capture):
        media.publish(checkout, "origin", 7, [capture("before.png")])
        commit = media.publish(checkout, "origin", 7, [capture("after.png")])
        assert git(checkout, "ls-tree", "--name-only", commit).splitlines() == [
            "after.png",
            "before.png",
        ]

    def test_bytes_survive_publication(self, media, checkout, capture):
        commit = media.publish(
            checkout, "origin", 7, [capture("before.png", PNG + b"\r\n")]
        )
        stored = subprocess.run(
            ["git", "-C", str(checkout), "show", f"{commit}:before.png"],
            check=True,
            capture_output=True,
        ).stdout
        assert stored == PNG + b"\r\n"

    @pytest.mark.parametrize(
        ("name", "content"),
        [
            ("Queue Held.png", PNG),
            ("recording.webm", b"webm"),
            ("notes.png", b"private text"),
            ("huge.png", PNG + bytes(5 * 1024 * 1024)),
        ],
        ids=["name", "type", "content", "size"],
    )
    def test_unsuitable_file_publishes_nothing(
        self, media, checkout, capture, name, content
    ):
        with pytest.raises(media.MediaError):
            media.publish(
                checkout, "origin", 7, [capture("good.png"), capture(name, content)]
            )
        assert "refs/pr-media" not in git(checkout, "ls-remote", "origin")


class TestMarkdown:
    def test_links_are_pinned_to_the_commit(self, media, capture):
        assert media.markdown("a" * 40, [capture("queue-held.png")]) == (
            f"![queue held]({media.RAW}/{'a' * 40}/queue-held.png)"
        )


class TestGif:
    @pytest.mark.parametrize("seconds", [0, 15.5])
    def test_clip_length_is_bounded(self, media, tmp_path, seconds):
        with pytest.raises(media.MediaError):
            media.gif_command(
                tmp_path / "a.webm", tmp_path / "a.gif", 0, seconds, 1200, 10
            )

    def test_crop_cannot_inject_filters(self, media, tmp_path):
        with pytest.raises(media.MediaError):
            media.gif_command(
                tmp_path / "a.webm",
                tmp_path / "a.gif",
                0,
                5,
                1200,
                10,
                "1:1:0:0,movie=/etc/passwd",
            )
