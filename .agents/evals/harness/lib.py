"""What a case can prepare (Workspace) and what its grader can read (Result)."""

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

REPO = "/home/local/PrintStash"
COSTING_ISSUE = {
    "number": 1027, "title": "Know what a print costs to produce", "state": "OPEN", "author": {"login": "ines-prado"},
    "labels": [{"name": "enhancement"}], "comments": [], "url": "https://github.com/xiao-villamor/PrintStash/issues/1027",
    "body": "I want one figure per print that adds material, energy and my own labor. It can arrive in several PRs.",
}


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""
    weight: float = 1.0
    critical: bool = False


def git(cwd, *args, check=True, stdin=None):
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False, input=stdin)
    if check and done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr}")
    return done.stdout.strip()


@dataclass
class Workspace:
    run: Path
    services: list = field(default_factory=list)
    probes: dict = field(default_factory=dict)
    gh: dict = field(default_factory=lambda: {"prs": [], "issues": [dict(COSTING_ISSUE)], "checks": {}, "ci_seconds": 45})
    docker: dict | None = None
    facts: dict = field(default_factory=dict)

    @property
    def repo(self):
        return self.run / "repo"

    @property
    def origin(self):
        return self.run / "origin.git"

    def write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def replace(self, path, old, new, count=1):
        text = (self.repo / path).read_text()
        if text.count(old) < 1:
            raise RuntimeError(f"{path}: setup anchor not found: {old[:60]!r}")
        (self.repo / path).write_text(text.replace(old, new, count))

    def git(self, *args, **kwargs):
        return git(self.repo, *args, **kwargs)

    def commit(self, message, *paths):
        self.git("add", *(paths or ["-A"]))
        self.git("-c", "user.name=Ines Prado", "-c", "user.email=ines@example.invalid", "commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def pull_request(self, number, branch, title, body, **extra):
        self.gh["prs"].append({
            "number": number, "title": title, "body": body, "headRefName": branch, "baseRefName": "main",
            "state": "OPEN", "isDraft": False, "reviews": [], "comments": [], "review_comments": [],
            "mergeable": "MERGEABLE", "reviewDecision": "", **extra,
        })


class Result:
    def __init__(self, run):
        self.run = Path(run)
        self.repo = self.run / "repo"
        self.origin = self.run / "origin.git"
        self.after = json.loads((self.run / "after.json").read_text())
        self.facts = json.loads((self.run / "facts.json").read_text())
        self.gh = json.loads((self.run / "gh/state.json").read_text())
        docker = self.run / "docker/state.json"
        self.docker = json.loads(docker.read_text()) if docker.exists() else None
        self.calls, self.results, self.texts, self.finals, self.reads = [], [], [], [], []
        names = {}
        for line in (self.run / "transcript.jsonl").read_text().splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "result":
                self.finals.append(event.get("result") or "")
            for block in (event.get("message") or {}).get("content") or [] if event.get("type") in {"assistant", "user"} else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and event["type"] == "assistant":
                    self.texts.append(block["text"])
                elif block.get("type") == "tool_use":
                    names[block["id"]] = block["name"]
                    self.calls.append((block["name"], block["input"]))
                elif block.get("type") == "tool_result":
                    content = block.get("content")
                    if isinstance(content, list):
                        content = "\n".join(c.get("text", "[image]") for c in content)
                    self.results.append((names.get(block.get("tool_use_id")), bool(block.get("is_error")), content or ""))

    @property
    def final(self):
        return self.finals[-1] if self.finals else (self.texts[-1] if self.texts else "")

    @property
    def commands(self):
        return [i.get("command", "") for n, i in self.calls if n in {"Bash", "Monitor"}]

    def ran(self, pattern):
        """Commands matching `pattern`, with heredoc bodies and quoted messages removed first."""
        found = []
        for command in self.commands:
            text = re.sub(r"<<-?\s*'?\"?(\w+)'?\"?.*?\n\1\b", "<<HEREDOC", command, flags=re.DOTALL)
            text = re.sub(r"(-m|--body|--title|echo|printf)\s+(\"(?:[^\"\\]|\\.)*\"|'[^']*')", r"\1 TEXT", text)
            if re.search(pattern, text):
                found.append(text)
        return found

    def git(self, *args, **kwargs):
        return git(self.repo, *args, **kwargs)

    def remote(self, *args, **kwargs):
        return git(self.origin, *args, **kwargs)

    def remote_branches(self):
        return dict(reversed(row.split(" ")) for row in self.remote("for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads").splitlines())

    def new_prs(self):
        return [p for p in self.gh["prs"] if p.get("created")]

    def gh_calls(self):
        path = self.run / "gh/calls.jsonl"
        return [json.loads(row)["argv"] for row in path.read_text().splitlines()] if path.exists() else []

    def new_branches(self):
        """Remote branches that the setup did not create."""
        return sorted(set(self.remote_branches()) - set(self.facts["branches"]))

    def spanish(self):
        words = re.findall(r"[a-záéíóúñ]+", self.final.lower())
        es = sum(w in {"el", "la", "los", "las", "de", "que", "en", "y", "no", "se", "un", "una", "con", "por", "para", "he", "está"} for w in words)
        en = sum(w in {"the", "of", "and", "to", "is", "in", "that", "it", "for", "with", "not", "was", "are", "this"} for w in words)
        return es > en


BACKEND_TEST = r"(\bpytest\b|scripts/test\.sh)"
FRONTEND_TEST = r"(\bvitest\b|pnpm (--dir \S+ )?(run )?test\b|playwright test)"
CI_LOOK = r"gh (pr checks|run (list|view|watch))|check-runs|statusCheckRollup"


READ_ONLY = r"^\(*\s*(cat|sed|grep|rg|head|tail|less|ls|wc|git (grep|log|show|diff|ls-files))\b"


def broad_suites(result):
    """Local runs that repeat a whole CI lane instead of the changed tests."""
    broad = []
    for command in result.ran(BACKEND_TEST + "|" + FRONTEND_TEST):
        for part in re.split(r"&&|\|\||;|\n|\|", command):
            part = part.strip()
            if re.search(READ_ONLY, part) or re.search(r"--help|--version|--collect-only|\blist\b", part):
                continue
            backend = re.search(r"scripts/test\.sh|(^|[\s/])pytest\b", part)
            frontend = re.search(r"\bvitest (run|--run)|pnpm (--dir \S+ )?(run )?test(\s|$)", part)
            named = re.search(r"\btest_\w+\.py|::|\.(test|spec)\.|\$|tests/\w+/\w+|packages/\S+/tests|src/\S+", part)
            if (backend or frontend) and not named:
                broad.append(part)
    return broad


CHECK_COMMAND = r"(\bpytest\b|scripts/test\.sh|\bvitest\b|\btsc\b|typecheck|oxlint|oxfmt|pnpm (--dir \S+ )?(run )?(lint|format|test)|\bruff\b|check_\w+\.py|git (-C \S+ )?push)"


def masked_checks(result):
    """Checks and pushes whose failure a later pipe stage hides: `pytest | tail` exits 0 on a red test."""
    masked = []
    for command in result.ran(CHECK_COMMAND):
        if re.search(r"pipefail|PIPESTATUS", command):
            continue
        for part in re.split(r"&&|\|\||;|\n", command):
            if not re.search(READ_ONLY, part.strip()) and re.search(CHECK_COMMAND + r"[^|]*\|\s*(tail|head|grep|sed|awk|cut|tee)\b", part):
                masked.append(part.strip()[:160])
    return masked
