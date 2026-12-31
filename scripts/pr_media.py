"""Turn UI captures into pull request media and publish it outside every branch.

Recordings become GIFs and PNGs are kept as they are. `publish` commits the files
to `refs/pr-media/<pr>`, which ordinary clones do not fetch, and prints Markdown
pinned to that commit. Published media is public and permanent.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

RAW = "https://raw.githubusercontent.com/xiao-villamor/PrintStash"
MAX_BYTES = 5 * 1024 * 1024
MAX_SECONDS = 15
SIGNATURES = {".png": b"\x89PNG\r\n\x1a\n", ".gif": b"GIF8"}
CROP = re.compile(r"\d+:\d+:\d+:\d+")
NAME = re.compile(r"[a-z0-9][a-z0-9-]*\.(?:png|gif)")


class MediaError(Exception):
    """The capture cannot be published as it stands."""


def gif_command(
    source: Path,
    target: Path,
    start: float,
    seconds: float,
    width: int,
    fps: int,
    crop: str | None = None,
) -> list[str]:
    if not 0 < seconds <= MAX_SECONDS:
        raise MediaError(
            f"a GIF lasts between 0 and {MAX_SECONDS} seconds; got {seconds}"
        )
    if start < 0:
        raise MediaError(f"the clip cannot start at {start} seconds")
    if crop is not None and not CROP.fullmatch(crop):
        raise MediaError(f"{crop} is not a width:height:x:y crop")
    region = f"crop={crop}," if crop else ""
    graph = (
        f"{region}fps={fps},scale={width}:-2:flags=lanczos,split[a][b];"
        "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle"
    )
    clip = ["-ss", str(start), "-t", str(seconds), "-i", str(source)]
    return ["ffmpeg", "-v", "error", "-y", *clip, "-filter_complex", graph, str(target)]


def check_name(path: Path) -> None:
    if not NAME.fullmatch(path.name):
        raise MediaError(f"{path.name}: use a lowercase kebab-case .png or .gif name")


def check(path: Path) -> None:
    check_name(path)
    content = path.read_bytes()
    if not content.startswith(SIGNATURES[path.suffix]):
        raise MediaError(f"{path.name}: the content is not a {path.suffix[1:].upper()}")
    if len(content) > MAX_BYTES:
        raise MediaError(f"{path.name}: {len(content)} bytes exceeds {MAX_BYTES}")


def git(repo: Path, *args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if done.returncode:
        raise MediaError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def publish(repo: Path, remote: str, pr: int, files: list[Path]) -> str:
    if pr < 1:
        raise MediaError(f"{pr} is not a pull request number")
    root = Path(git(repo, "rev-parse", "--show-toplevel"))
    for path in files:
        check(path)
        source = path.resolve()
        inside = source.relative_to(root) if source.is_relative_to(root) else source
        if "reports" in inside.parts:
            raise MediaError(f"{path}: reports/ is private; capture to .pr-media/")
    if len({path.name for path in files}) != len(files):
        raise MediaError("two files share a name")

    ref = f"refs/pr-media/{pr}"
    previous = git(repo, "ls-remote", remote, ref).partition("\t")[0]
    entries: dict[str, str] = {}
    if previous:
        git(repo, "fetch", "--quiet", "--no-write-fetch-head", remote, ref)
        for line in git(repo, "ls-tree", "--full-tree", previous).splitlines():
            entries[line.partition("\t")[2]] = line
    for path in files:
        blob = git(repo, "hash-object", "-w", "--no-filters", str(path.resolve()))
        entries[path.name] = f"100644 blob {blob}\t{path.name}"

    tree = git(repo, "mktree", stdin="".join(f"{line}\n" for line in entries.values()))
    parent = ["-p", previous] if previous else []
    commit = git(
        repo, "commit-tree", tree, *parent, "-m", f"docs: media for pull request {pr}"
    )
    git(
        repo,
        "push",
        "--quiet",
        f"--force-with-lease={ref}:{previous}",
        remote,
        f"{commit}:{ref}",
    )
    return commit


def markdown(commit: str, files: list[Path]) -> str:
    return "\n\n".join(
        f"![{path.stem.replace('-', ' ')}]({RAW}/{commit}/{quote(path.name)})"
        for path in files
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    convert = commands.add_parser("gif", help="convert part of a recording to a GIF")
    convert.add_argument("source", type=Path)
    convert.add_argument("target", type=Path)
    convert.add_argument("--start", type=float, default=0)
    convert.add_argument("--seconds", type=float, default=8)
    convert.add_argument("--width", type=int, default=1200)
    convert.add_argument("--fps", type=int, default=10)
    convert.add_argument("--crop", help="width:height:x:y in source pixels")
    upload = commands.add_parser(
        "publish", help="publish PNG and GIF files for a pull request"
    )
    upload.add_argument("pr", type=int)
    upload.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "gif":
            check_name(args.target)
            if args.target.suffix != ".gif":
                raise MediaError(f"{args.target.name}: the target must be a .gif")
            command = gif_command(
                args.source,
                args.target,
                args.start,
                args.seconds,
                args.width,
                args.fps,
                args.crop,
            )
            subprocess.run(command, check=True)
            check(args.target)
            print(f"{args.target} {args.target.stat().st_size // 1024} KB")
        else:
            commit = publish(Path.cwd(), "origin", args.pr, args.files)
            print(markdown(commit, args.files))
    except (MediaError, OSError, subprocess.CalledProcessError) as error:
        print(f"pr_media: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
