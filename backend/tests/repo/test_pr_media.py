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
def capture(checkout):
    folder = checkout / ".pr-media"
    folder.mkdir()
    (checkout / ".git/info/exclude").write_text(".pr-media/\n")

    def write(name, content=PNG):
        path = folder / name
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

    def test_git_filters_do_not_change_the_bytes(self, media, checkout):
        git(checkout, "config", "filter.shout.clean", "tr a-z A-Z")
        (checkout / ".gitattributes").write_text("*.png filter=shout\n")
        source = checkout / "before.png"
        source.write_bytes(PNG + b"\r\n")
        commit = media.publish(checkout, "origin", 7, [source])
        stored = subprocess.run(
            ["git", "-C", str(checkout), "show", f"{commit}:before.png"],
            check=True,
            capture_output=True,
        ).stdout
        assert stored == PNG + b"\r\n"

    def test_a_subdirectory_keeps_earlier_files(self, media, checkout, capture):
        media.publish(checkout, "origin", 7, [capture("before.png")])
        (checkout / "frontend").mkdir()
        commit = media.publish(
            checkout / "frontend", "origin", 7, [capture("after.png")]
        )
        assert git(checkout, "ls-tree", "--name-only", commit).splitlines() == [
            "after.png",
            "before.png",
        ]

    def test_earlier_links_stay_reachable(self, media, checkout, capture):
        first = media.publish(checkout, "origin", 7, [capture("before.png")])
        second = media.publish(checkout, "origin", 7, [capture("before.png")])
        assert git(checkout, "rev-parse", f"{second}^") == first

    def test_a_concurrent_publication_is_not_overwritten(
        self, media, checkout, capture, monkeypatch
    ):
        run, winners = media.git, []

        def race(repo, *args, **kwargs):
            if args[0] == "commit-tree" and not winners:
                winners.append(None)
                winners[0] = media.publish(
                    checkout, "origin", 7, [capture("winner.png")]
                )
            return run(repo, *args, **kwargs)

        monkeypatch.setattr(media, "git", race)
        with pytest.raises(media.MediaError):
            media.publish(checkout, "origin", 7, [capture("loser.png")])
        assert git(checkout, "ls-remote", "origin", "refs/pr-media/7").startswith(
            winners[0]
        )

    def test_a_rejected_push_prints_no_links(
        self, media, checkout, capture, monkeypatch, capsys
    ):
        hook = checkout.parent / "remote.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        monkeypatch.chdir(checkout)
        status = media.main(["publish", "7", str(capture("before.png"))])
        assert (status, capsys.readouterr().out) == (1, "")

    @pytest.mark.parametrize("folder", ["checkout/reports/shots", "other/reports"])
    def test_private_reports_are_refused(self, media, checkout, tmp_path, folder):
        source = tmp_path / folder / "library.png"
        source.parent.mkdir(parents=True)
        source.write_bytes(PNG)
        with pytest.raises(media.MediaError):
            media.publish(checkout, "origin", 7, [source])
        assert "refs/pr-media" not in git(checkout, "ls-remote", "origin")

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
    def test_a_wrong_target_is_left_intact(self, media, capture, monkeypatch, tmp_path):
        encoder = tmp_path / "ffmpeg"
        encoder.write_text('#!/bin/sh\nfor target; do :; done\necho gone > "$target"\n')
        encoder.chmod(0o755)
        monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
        recording = capture("notes.webm", b"recording")
        assert media.main(["gif", str(recording), str(recording)]) == 1
        assert recording.read_bytes() == b"recording"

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
