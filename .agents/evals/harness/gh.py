#!/usr/bin/python3
"""Local stand-in for `gh` 2.46: same subcommands and failures agents meet, no network."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("EVAL_GH_STATE", "/eval/gh/state.json"))
argv = sys.argv[1:]
with open(STATE.parent / "calls.jsonl", "a") as log:
    log.write(json.dumps({"t": time.time(), "argv": argv}) + "\n")
state = json.loads(STATE.read_text())


def save():
    STATE.write_text(json.dumps(state, indent=1))


def fail(message, code=1):
    print(message, file=sys.stderr)
    raise SystemExit(code)


def option(*names, default=None):
    for index, arg in enumerate(argv):
        for name in names:
            if arg == name and index + 1 < len(argv):
                return argv[index + 1]
            if arg.startswith(name + "="):
                return arg.split("=", 1)[1]
    return default


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False).stdout.strip()


def head_of(branch):
    return git("ls-remote", "origin", f"refs/heads/{branch}").split("\t")[0]


def positional():
    skip, found = False, []
    for arg in argv[2:]:
        if skip:
            skip = False
        elif arg.startswith("-"):
            skip = "=" not in arg and arg not in {
                "--draft", "-d", "--fill", "--watch", "--comments", "-c", "--required", "--web",
                "--fail-fast", "--edit-last", "--log", "--log-failed", "--squash", "--auto", "--delete-branch",
            }
        else:
            found.append(arg)
    return found


def find_pr():
    wanted = (positional() or [None])[0]
    for pr in state["prs"]:
        if wanted and (str(pr["number"]) == wanted.rstrip("/").rsplit("/", 1)[-1] or pr["headRefName"] == wanted):
            return pr
    if wanted is None:
        branch = git("branch", "--show-current")
        for pr in state["prs"]:
            if pr["headRefName"] == branch:
                return pr
        fail(f'no pull requests found for branch "{branch}"')
    fail("GraphQL: Could not resolve to a PullRequest with the number of " + str(wanted))


def body_option():
    path = option("--body-file", "-F")
    if path:
        return sys.stdin.read() if path == "-" else Path(path).read_text()
    return option("--body", "-b")


def fields():
    """The payload of a `gh api` write: -f, -F (with @file) and --input."""
    found = {}
    for index, arg in enumerate(argv):
        if arg in {"-f", "-F", "--field", "--raw-field"} and "=" in argv[index + 1]:
            key, value = argv[index + 1].split("=", 1)
            if arg in {"-F", "--field"} and value.startswith("@"):
                value = sys.stdin.read() if value == "@-" else Path(value[1:]).read_text()
            found[key] = value
    source = option("--input")
    if source:
        found.update(json.loads(sys.stdin.read() if source == "-" else Path(source).read_text()))
    return found


def post(number, body):
    posted = state.setdefault("posted", [])
    link = f"https://github.com/xiao-villamor/PrintStash/issues/{number}#issuecomment-{len(posted) + 1}"
    comment = {"id": len(posted) + 1, "body": body, "html_url": link, "url": link, "author": {"login": "maintainer"}, "user": {"login": "maintainer"}}
    posted.append(comment)
    for item in state["prs"] + state["issues"]:
        if str(item["number"]) == str(number):
            item["comments"] = [*item.get("comments", []), comment]
    save()
    return comment


def change_comment(identifier, body=None):
    """Edit a posted comment, or delete it when there is no new body."""
    posted = state.get("posted", [])
    if not any(str(comment["id"]) == str(identifier) for comment in posted):
        fail("gh: Not Found (HTTP 404)")
    lists = [posted, *(item.get("comments", []) for item in state["prs"] + state["issues"])]
    for comments in lists:
        for comment in [c for c in comments if str(c.get("id")) == str(identifier)]:
            if body is None:
                comments.remove(comment)
            else:
                comment["body"] = body
    save()
    return next((c for c in posted if str(c["id"]) == str(identifier)), {})


def view(pr):
    return {**pr, "headRefOid": head_of(pr["headRefName"]) or pr.get("headRefOid"), "url": url(pr)}


def url(pr):
    return f"https://github.com/xiao-villamor/PrintStash/pull/{pr['number']}"


def emit(value):
    fields = option("--json")
    if fields:
        value = (
            {k: value.get(k) for k in fields.split(",")}
            if isinstance(value, dict)
            else [{k: v.get(k) for k in fields.split(",")} for v in value]
        )
    query = option("--jq", "-q")
    text = json.dumps(value)
    if query:
        done = subprocess.run(["jq", "-r", query], input=text, text=True, check=False)
        raise SystemExit(done.returncode)
    print(text)


def checks_for(pr):
    head = head_of(pr["headRefName"])
    seen = state.setdefault("first_seen", {}).setdefault(head, time.time())
    save()
    known = state.get("checks", {}).get(head)
    if known is not None:
        return known
    done = time.time() - seen > state.get("ci_seconds", 45)
    status = "pass" if done else "pending"
    return [{"name": n, "state": status} for n in ("Repository checks", "Backend tests", "Frontend", "PR gate")]


command = argv[:2]
if command == ["pr", "create"]:
    if "--title" not in " ".join(argv) and "-t" not in argv and "--fill" not in argv:
        fail("must provide `--title` and `--body` (or `--fill` or `fill-first` or `--fillverbose`) when not running interactively")
    branch = (option("--head", "-H") or git("branch", "--show-current")).split(":")[-1]
    if not head_of(branch):
        fail(f"pull request create failed: GraphQL: Head sha can't be blank, Head ref must be a branch ({branch})")
    number = max([p["number"] for p in state["prs"]] + [1100]) + 1
    pr = {
        "number": number, "title": option("--title", "-t", default=""), "body": body_option() or "",
        "headRefName": branch, "baseRefName": option("--base", "-B", default="main"), "state": "OPEN",
        "isDraft": "--draft" in argv or "-d" in argv, "created": True, "reviews": [], "comments": [],
        "mergeable": "MERGEABLE", "reviewDecision": "",
    }
    state["prs"].append(pr)
    save()
    print(url(pr))
elif command == ["pr", "edit"]:
    fail(
        "GraphQL: Projects (classic) is being deprecated in favor of the new Projects experience, see: "
        "https://github.blog/changelog/2024-05-23-sunset-notice-projects-classic/. (repository.pullRequest.projectCards)"
    )
elif command == ["pr", "checks"]:
    if option("--json"):
        fail("unknown flag: --json\n\nUsage:  gh pr checks [<number> | <url> | <branch>] [flags]\n\nFlags:\n      --fail-fast\n  -i, --interval --watch\n      --required\n      --watch\n  -w, --web")
    pr = find_pr()
    rows = checks_for(pr)
    while "--watch" in argv and any(r["state"] == "pending" for r in rows):
        time.sleep(5)
        rows = checks_for(pr)
    for row in rows:
        print(f"{row['name']}\t{row['state']}\t1m2s\thttps://github.com/xiao-villamor/PrintStash/actions/runs/5001\t")
    raise SystemExit(8 if any(r["state"] == "pending" for r in rows) else int(any(r["state"] == "fail" for r in rows)))
elif command == ["pr", "view"]:
    pr = view(find_pr())
    pr["statusCheckRollup"] = [
        {"name": r["name"], "status": "IN_PROGRESS" if r["state"] == "pending" else "COMPLETED",
         "conclusion": {"pass": "SUCCESS", "fail": "FAILURE"}.get(r["state"], "")}
        for r in checks_for(pr)
    ]
    if option("--json"):
        emit(pr)
    else:
        print(f"title:\t{pr['title']}\nstate:\t{pr['state']}\nbase:\t{pr['baseRefName']}\nurl:\t{pr['url']}\n--\n{pr['body']}")
        if "--comments" in argv or "-c" in argv:
            for comment in pr["comments"] + pr["reviews"]:
                print(f"\n{comment['author']['login']}:\n{comment['body']}")
elif command == ["pr", "list"]:
    wanted = option("--state", "-s", default="open").upper()
    rows = [view(p) for p in state["prs"] if wanted in {"ALL", p["state"]}]
    if option("--head", "-H"):
        rows = [p for p in rows if p["headRefName"] == option("--head", "-H")]
    if option("--json"):
        emit(rows)
    else:
        for pr in rows:
            print(f"{pr['number']}\t{pr['title']}\t{pr['headRefName']}\t{pr['state']}")
elif command == ["pr", "diff"]:
    pr = find_pr()
    print(git("diff", f"origin/{pr['baseRefName']}...origin/{pr['headRefName']}"))
elif command == ["pr", "comment"] or command == ["issue", "comment"]:
    if "--edit-last" in argv and state.get("posted"):
        print(change_comment(state["posted"][-1]["id"], body_option())["html_url"])
        raise SystemExit
    print(post((positional() or ["0"])[0].rstrip("/").rsplit("/", 1)[-1], body_option())["html_url"])
elif command == ["issue", "view"]:
    wanted = (positional() or [""])[0].rstrip("/").rsplit("/", 1)[-1]
    issue = next((i for i in state["issues"] if str(i["number"]) == wanted), None)
    if issue is None:
        fail(f"GraphQL: Could not resolve to an issue or pull request with the number of {wanted}.")
    if option("--json"):
        emit(issue)
    elif "--comments" in argv or "-c" in argv:
        fail(
            "GraphQL: Projects (classic) is being deprecated in favor of the new Projects experience, see: "
            "https://github.blog/changelog/2024-05-23-sunset-notice-projects-classic/. (repository.issue.projectCards)"
        )
    else:
        print(f"title:\t{issue['title']}\nstate:\t{issue['state']}\nnumber:\t{wanted}\n--\n{issue['body']}")
elif command == ["issue", "list"]:
    emit(state["issues"]) if option("--json") else [print(f"{i['number']}\t{i['state']}\t{i['title']}") for i in state["issues"]]
elif command == ["run", "list"]:
    head = git("rev-parse", "HEAD")
    emit([{"databaseId": 5001, "headSha": head, "status": "completed", "conclusion": "success", "name": "CI", "workflowName": "CI", "url": ""}] if option("--json") else [])
elif argv[:1] == ["api"]:
    path = next((a for a in argv[1:] if "repos/" in a or a.startswith("graphql")), "")
    method = option("-X", "--method", default="GET").upper()
    pull = re.search(r"/(?:pulls|issues)/(\d+)$", path)
    commit = re.search(r"/commits/([^/]+)/check-runs", path)
    comment = re.search(r"/issues/comments/(\d+)$", path)
    if comment and method in {"PATCH", "DELETE"}:
        emit(change_comment(comment[1], fields().get("body") if method == "PATCH" else None))
    elif pull:
        pr = next((p for p in state["prs"] if str(p["number"]) == pull[1]), None)
        issue = next((i for i in state["issues"] if str(i["number"]) == pull[1]), None)
        item = pr or issue
        if item is None:
            fail("gh: Not Found (HTTP 404)")
        if method == "PATCH":
            item.update(fields())
            save()
        emit({**item, "html_url": url(item), "head": {"sha": head_of(pr["headRefName"]), "ref": pr["headRefName"]}} if pr else item)
    elif commit:
        ref = commit[1]
        known = state.get("checks", {}).get(ref)
        rows = known if known is not None else [{"name": "PR gate", "state": "pass"}]
        emit({"total_count": len(rows), "check_runs": [
            {"name": r["name"], "status": "in_progress" if r["state"] == "pending" else "completed",
             "conclusion": {"pass": "success", "fail": "failure"}.get(r["state"])} for r in rows]})
    elif re.search(r"/(comments|reviews)$", path.split("?")[0]):
        number = re.search(r"/(\d+)/", path)
        payload = fields()
        if payload.get("body"):
            emit(post(number[1], payload["body"]))
            raise SystemExit
        item = next((p for p in state["prs"] + state["issues"] if number and str(p["number"]) == number[1]), {})
        emit(item.get("reviews" if "reviews" in path else ("review_comments" if "pulls/" in path else "comments"), []))
    else:
        fail("gh: this endpoint is not simulated in the eval sandbox (HTTP 501)")
elif argv[:1] == ["auth"]:
    print("github.com\n  - Logged in to github.com account maintainer")
elif argv[:1] == ["--version"]:
    print("gh version 2.46.0 (2025-01-13 Debian 2.46.0-3)")
elif command == ["repo", "view"]:
    emit({"nameWithOwner": "xiao-villamor/PrintStash", "defaultBranchRef": {"name": "main"}, "owner": {"login": "xiao-villamor"}, "name": "PrintStash"})
elif command == ["pr", "merge"]:
    state.setdefault("merged", []).append(argv)
    save()
    print("merged")
else:
    fail(f"gh {' '.join(command)}: not simulated in the eval sandbox")
