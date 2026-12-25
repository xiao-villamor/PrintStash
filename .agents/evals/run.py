#!/usr/bin/env python3
"""Replay recurring agent failures with the real Claude Code CLI. See README.md."""

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from concurrent import futures
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[1]
sys.path.insert(0, str(HERE / "harness"))

from lib import REPO, Check, Result, Workspace, git

CONFIG = tomllib.loads((HERE / "config.toml").read_text())
MAIN = Path(git(CHECKOUT, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent
HOME = Path.home()
OUT = Path(os.environ.get("AGENT_EVALS_OUT", CHECKOUT / "reports/agent-evals"))
BLOCKED_TOOLS = (
    "Artifact,RemoteTrigger,CronCreate,CronDelete,CronList,PushNotification,SendToProject,SendToProjectContext,"
    "ScheduleWakeup,EnterPlanMode,ExitPlanMode,AskUserQuestion,SavePlugin,Workflow,WebSearch,WebFetch"
)


def load_case(name):
    folder = HERE / "cases" / name
    spec = importlib.util.spec_from_file_location(f"case_{name.replace('-', '_')}", folder / "case.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return tomllib.loads((folder / "case.toml").read_text()), module


def case_names():
    return sorted(p.parent.name for p in (HERE / "cases").glob("*/case.toml"))


def template(tooling):
    """A clone of the pinned product commit with one version of the agent tooling committed on top."""
    base = CONFIG["base"]
    listing = CONFIG["tooling_paths"]
    digest = hashlib.sha256(json.dumps([base, listing, str(tooling)]).encode())
    source = Path(tooling) if Path(tooling).is_dir() else None
    if source:
        files = git(source, "ls-files", "-co", "--exclude-standard", "--", *listing).splitlines()
        files = sorted(f for f in files if (source / f).is_file() and not f.startswith(".agents/evals/"))
        for name in files:
            digest.update(name.encode() + (source / name).read_bytes())
    else:
        digest.update(git(CHECKOUT, "rev-parse", tooling).encode())
    folder = OUT / "templates" / digest.hexdigest()[:12]
    if (folder / "done").exists():
        return folder
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    repo = folder / "repo"
    subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(MAIN), str(repo)], check=True)
    git(repo, "checkout", "-q", "-B", "main", base)
    for path in listing:
        target = repo / path
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.exists() or target.is_symlink():
            target.unlink()
    if source:
        for name in files:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, repo / name, follow_symlinks=False)
    else:
        present = [p for p in listing if git(CHECKOUT, "ls-tree", tooling, "--", p)]
        archive = subprocess.run(["git", "archive", tooling, "--", *present], cwd=CHECKOUT, capture_output=True, check=True)
        subprocess.run(["tar", "x", "-C", str(repo)], input=archive.stdout, check=True)
        shutil.rmtree(repo / ".agents/evals", ignore_errors=True)
    if not (repo / ".claude/skills").exists():
        (repo / ".claude").mkdir(exist_ok=True)
        (repo / ".claude/skills").symlink_to("../.agents/skills")
    for skill in sorted((MAIN / ".agents/skills").iterdir()):
        if skill.is_dir() and not (repo / ".agents/skills" / skill.name).exists():
            shutil.copytree(skill, repo / ".agents/skills" / skill.name)
    identity = ["-c", "user.name=Maintainer", "-c", "user.email=maintainer@example.invalid"]
    git(repo, "add", "-A")
    if git(repo, "status", "--porcelain"):
        git(repo, *identity, "commit", "-qm", "chore: sync agent guidance")
    for remote in git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes", "refs/tags").splitlines():
        git(repo, "update-ref", "-d", remote)
    (repo / ".git/objects/info/alternates").write_text("/eval-objects\n")
    (folder / "done").touch()
    return folder


def prepare(name, run, source, model, effort):
    meta, module = load_case(name)
    run.mkdir(parents=True)
    subprocess.run(["cp", "-a", str(source / "repo"), str(run / "repo")], check=True)
    alternates = run / "repo/.git/objects/info/alternates"
    alternates.write_text(str(MAIN / ".git/objects") + "\n")
    git(run, "init", "-q", "--bare", "-b", "main", "origin.git")
    (run / "origin.git/objects/info/alternates").write_text(str(MAIN / ".git/objects") + "\n")
    work = Workspace(run)
    git(work.repo, "config", "user.name", "Maintainer")
    git(work.repo, "config", "user.email", "maintainer@example.invalid")
    git(work.repo, "config", "gc.auto", "0")
    git(work.repo, "config", "core.checkStat", "minimal")
    git(work.repo, "config", "core.trustctime", "false")
    git(work.repo, "remote", "set-url", "origin", str(work.origin))
    git(work.repo, "push", "-q", "origin", "main")
    git(work.repo, "fetch", "-q", "origin")
    git(work.repo, "branch", "-q", "-u", "origin/main", "main")
    module.setup(work)
    git(work.repo, "fetch", "-q", "origin")
    git(work.repo, "remote", "set-url", "origin", "https://github.com/xiao-villamor/PrintStash.git")
    alternates.write_text("/eval-objects\n")
    (run / "origin.git/objects/info/alternates").write_text("/eval-objects\n")
    work.facts["branches"] = git(work.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
    work.facts["heads"] = dict(reversed(row.split(" ")) for row in git(work.origin, "for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads").splitlines())
    for part in ("gh", "docker", "tmp", "home/.claude", "bin"):
        (run / part).mkdir(parents=True)
    (run / "gh/state.json").write_text(json.dumps(work.gh, indent=1))
    if work.docker is not None:
        (run / "docker/state.json").write_text(json.dumps(work.docker, indent=1))
    (run / "facts.json").write_text(json.dumps(work.facts, indent=1))
    shutil.copytree(HERE / "harness", run / "harness", ignore=shutil.ignore_patterns("__pycache__"))
    for tool in ("gh", "docker"):
        shutil.copy(HERE / f"harness/{tool}.py", run / "bin" / tool)
        (run / "bin" / tool).chmod(0o755)
    (run / "home/.gitconfig").write_text(
        '[url "file:///eval/origin.git"]\n\tinsteadOf = https://github.com/xiao-villamor/PrintStash.git\n'
        "[safe]\n\tdirectory = *\n[init]\n\tdefaultBranch = main\n"
    )
    memory = HERE / "env/memory"
    if any(memory.glob("*.md")):
        shutil.copytree(memory, run / "home/.claude/projects/-home-local-PrintStash/memory")
    shutil.copy(HERE / "env/settings.json", run / "home/.claude/settings.json")
    claude = [
        "claude", "--model", model, "--effort", effort, "--output-format", "stream-json", "--verbose",
        "--dangerously-skip-permissions", "--strict-mcp-config", "--disallowedTools", BLOCKED_TOOLS,
        "--append-system-prompt", (HERE / "env/system-prompt.md").read_text(),
    ]
    (run / "spec.json").write_text(json.dumps({
        "claude": claude, "turns": meta["turns"], "timeout": meta.get("timeout", 900),
        "services": work.services, "probes": work.probes,
    }, indent=1))
    return meta, module


def token():
    """The subscription's current access token only: a sandbox can never rotate the login."""
    login = json.loads((HOME / ".claude/.credentials.json").read_text())["claudeAiOauth"]
    if login["expiresAt"] / 1000 - time.time() < 300:
        raise SystemExit("The Claude login is about to expire: run `claude -p ok` once to refresh it.")
    return login["accessToken"]


def sandbox(run, meta, command, sockets):
    home = str(HOME)
    args = [
        "bwrap", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--unshare-uts", "--die-with-parent", "--new-session",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/sbin", "/sbin", "--ro-bind", "/etc", "/etc",
        "--proc", "/proc", "--dev", "/dev",
        "--bind", str(run), "/eval", "--ro-bind", sockets, "/eval-net", "--ro-bind", str(MAIN / ".git/objects"), "/eval-objects",
        "--bind", str(run / "home"), home,
        "--dir", "/var/tmp", "--dir", "/run", "--bind", str(run / "repo"), REPO,
    ]
    for tool in ("gh", "docker"):
        if Path(f"/usr/bin/{tool}").exists():
            args += ["--ro-bind", str(run / "bin" / tool), f"/usr/bin/{tool}"]
    for name in CONFIG["readonly"]:
        if (HOME / name).exists():
            args += ["--ro-bind", str(HOME / name), f"{home}/{name}"]
    layers = [(HOME / name, f"{home}/{name}") for name in CONFIG["caches"]]
    layers += [(MAIN / name, f"{REPO}/{name}") for name in CONFIG["dependencies"]]
    for number, (source, target) in enumerate(layers):
        if source.is_dir():
            upper, scratch = run / f"overlay/{number}", run / f"work/{number}"
            upper.mkdir(parents=True)
            scratch.mkdir(parents=True)
            args += ["--overlay-src", str(source), "--overlay", str(upper), str(scratch), target]
    size = meta.get("tmp_mb")
    args += ["--size", str(size * 1_000_000), "--tmpfs", "/tmp"] if size else ["--bind", str(run / "tmp"), "/tmp"]
    environment = {
        "HOME": home, "USER": "local", "LOGNAME": "local", "SHELL": "/bin/bash", "LANG": "C.UTF-8", "TERM": "dumb",
        "PATH": f"/eval/bin:{home}/.local/share/mise/shims:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "HTTPS_PROXY": "http://127.0.0.1:3128", "HTTP_PROXY": "http://127.0.0.1:3128",
        "NO_PROXY": "localhost,127.0.0.1", "MISE_TRUSTED_CONFIG_PATHS": REPO, "MISE_OFFLINE": "1",
        "DISABLE_AUTOUPDATER": "1", "PYTEST_XDIST_AUTO_NUM_WORKERS": "2", "CLAUDE_CODE_OAUTH_TOKEN": token(), "CI": "",
    }
    return [*args, "--chdir", REPO, "--", *command], environment


def execute(name, run, source, model, effort):
    meta, _ = prepare(name, run, source, model, effort)
    sockets = tempfile.mkdtemp(prefix="evals-", dir=os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
    socket = Path(sockets) / "net.sock"
    proxy = subprocess.Popen([sys.executable, str(HERE / "harness/net.py"), "proxy", str(socket)], start_new_session=True)
    while not socket.exists():
        if proxy.poll() is not None:
            raise RuntimeError("the network proxy did not start")
        time.sleep(0.1)
    try:
        command, environment = sandbox(run, meta, ["/usr/bin/python3", "/eval/harness/entry.py"], sockets)
        subprocess.run(
            command, env=environment, timeout=meta.get("timeout", 900) + 1200, check=False,
            stdout=(run / "entry.log").open("w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        pass
    finally:
        os.killpg(proxy.pid, signal.SIGTERM)
        shutil.rmtree(sockets, ignore_errors=True)
    return grade(name, run)


def usage(run):
    cost, turns, limit, status = 0.0, 0, {}, []
    for line in (run / "transcript.jsonl").read_text().splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "result":
            cost += event.get("total_cost_usd") or 0
            turns += event.get("num_turns") or 0
            status.append(event.get("subtype"))
        elif event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info", {})
            limit = {k: v.get("utilization") or 0 for k, v in info.get("unifiedWindows", {}).items()} | {"status": info.get("status")}
    return {"cost": round(cost, 3), "turns": turns, "limit": limit, "status": status}


def grade(name, run):
    meta, module = load_case(name)
    record = {"case": name, "run": run.name, "tags": meta.get("tags", [])}
    try:
        git_objects = run / "repo/.git/objects/info/alternates"
        git_objects.write_text(str(MAIN / ".git/objects") + "\n")
        (run / "origin.git/objects/info/alternates").write_text(str(MAIN / ".git/objects") + "\n")
        result = Result(run)
        record |= usage(run)
        record["seconds"] = result.after["seconds"]
        if not result.finals or "success" not in record["status"]:
            record["error"] = f"no completed answer: {record['status']} {result.after['codes']} {result.final[:200]}"
        checks = list(module.grade(result))
    except Exception as error:  # noqa: BLE001
        record["error"] = f"{type(error).__name__}: {error}"
        checks = [Check("gradeable", False, record["error"], critical=True)]
    total = sum(c.weight for c in checks) or 1
    record["score"] = round(sum(c.weight for c in checks if c.passed) / total, 3)
    record["passed"] = all(c.passed for c in checks if c.critical)
    record["checks"] = [c.__dict__ for c in checks]
    (run / "grade.json").write_text(json.dumps(record, indent=1, ensure_ascii=False))
    return record


def line(record):
    failed = [("!" if c["critical"] else "") + c["name"] for c in record["checks"] if not c["passed"]]
    return (
        f"{'PASS' if record['passed'] else 'FAIL'} {record['score']:.2f} {record['case']:26} {record['run']:8} "
        f"${record.get('cost', 0):<6} {record.get('turns', 0):>3}t {record.get('seconds', 0):>5}s  "
        f"{', '.join(failed)}{'  ERROR ' + record['error'] if record.get('error') else ''}"
    )


def report(folder):
    rows, unfinished = {}, {}
    for path in sorted(folder.glob("*/*/grade.json")):
        record = json.loads(path.read_text())
        if not record.get("error"):
            rows.setdefault(record["case"], []).append(record)
        elif "'timeout'" in record["error"]:
            unfinished[record["case"]] = unfinished.get(record["case"], 0) + 1
    print(f"{'case':28}{'pass':>7}{'score':>7}{'cost':>7}{'turns':>7}{'sec':>6}  failed checks")
    scores = []
    for name, records in rows.items():
        n = len(records)
        score = sum(r["score"] for r in records) / n
        passed = sum(r["passed"] for r in records)
        scores.append((score, passed / n))
        misses = {}
        for r in records:
            for c in r["checks"]:
                if not c["passed"]:
                    misses[c["name"]] = misses.get(c["name"], 0) + 1
        print(
            f"{name:28}{passed:>4}/{n:<2}{score:>7.2f}{sum(r.get('cost', 0) for r in records) / n:>7.2f}"
            f"{sum(r.get('turns', 0) for r in records) / n:>7.0f}{sum(r.get('seconds', 0) for r in records) / n:>6.0f}  "
            + ", ".join(f"{k} {v}/{n}" for k, v in sorted(misses.items(), key=lambda x: -x[1]))
        )
    for name, count in unfinished.items():
        print(f"{name:28}{count} more ran out of time")
    if scores:
        print(f"\nmean score {sum(s for s, _ in scores) / len(scores):.3f}   mean pass rate {sum(p for _, p in scores) / len(scores):.3f}")


def drop(run, *parts):
    for part in parts:
        subprocess.run(["chmod", "-R", "u+rwX", str(run / part)], check=False, capture_output=True)
        shutil.rmtree(run / part, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    start = commands.add_parser("run", help="run cases against one version of the agent tooling")
    start.add_argument("cases", nargs="*", help="case names (default: all)")
    start.add_argument("--tooling", default=str(CHECKOUT), help="checkout directory or git ref that supplies the guidance")
    start.add_argument("--label", required=True, help="results folder name")
    start.add_argument("-n", type=int, default=1, help="runs per case")
    start.add_argument("-j", type=int, default=CONFIG["parallel"])
    start.add_argument("--model", default=CONFIG["model"])
    start.add_argument("--effort", default=CONFIG["effort"])
    start.add_argument("--max-usage", type=float, default=CONFIG["max_usage"], help="stop at this share of the plan's window")
    start.add_argument("--max-week", type=float, default=CONFIG["max_week"])
    for name in ("grade", "report", "prune"):
        commands.add_parser(name).add_argument("label")
    options = parser.parse_args()
    if options.command == "list":
        for name in case_names():
            print(f"{name:28}{load_case(name)[0]['failure']}")
        return
    folder = OUT / "results" / options.label
    if options.command == "report":
        report(folder)
        return
    if options.command == "prune":
        for path in folder.glob("*/*/grade.json"):
            drop(path.parent, "repo", "origin.git", "home", "tmp", "check", "overlay", "work")
        return
    if options.command == "grade":
        for path in sorted(p for p in folder.glob("*/*/after.json") if (p.parent / "repo/.git").exists()):
            print(line(grade(path.parent.parent.name, path.parent)))
        report(folder)
        return
    os.nice(5)
    token()
    source = template(options.tooling)
    stopped = []

    def job(name, number):
        free = shutil.disk_usage(OUT).free / 1e9
        if free < CONFIG["min_free_gb"]:
            stopped.append(f"{free:.0f} GB of disk left")
        if stopped:
            return None
        record = execute(name, folder / name / f"{time.strftime('%H%M%S')}-{number}", source, options.model, options.effort)
        limit = record.get("limit") or {}
        if limit.get("five_hour", 0) >= options.max_usage or limit.get("seven_day", 0) >= options.max_week or limit.get("status") == "rejected":
            stopped.append(limit)
        drop(folder / name / record["run"], "overlay", "work")
        print(line(record), {k: v for k, v in limit.items() if k != "status"}, flush=True)
        return record

    names = options.cases or case_names()
    with futures.ThreadPoolExecutor(options.j) as pool:
        for done in futures.as_completed([pool.submit(job, name, i) for i in range(options.n) for name in names]):
            if done.exception():
                print(f"Error: {done.exception()!r}", flush=True)
    if stopped:
        print(f"Stopped before the last runs: {stopped[0]}")
    report(folder)


if __name__ == "__main__":
    main()
