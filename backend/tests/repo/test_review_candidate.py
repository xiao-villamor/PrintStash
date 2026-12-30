"""PR triage requires an exact, current review and never submits a write."""

import json
import os
import runpy
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from tests.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts/review_candidate.py"
BASE = "a" * 40
HEAD = "b" * 40
WORKFLOW = 123


def connection(*nodes):
    return {"nodes": list(nodes), "pageInfo": {"hasNextPage": False}}


@pytest.fixture
def gate():
    return {
        "__typename": "CheckRun",
        "name": "PR gate",
        "status": "COMPLETED",
        "conclusion": "SUCCESS",
        "checkSuite": {
            "app": {"databaseId": 15368},
            "workflowRun": {
                "databaseId": 456,
                "event": "pull_request",
                "workflow": {"databaseId": WORKFLOW},
            },
        },
    }


@pytest.fixture
def pr(gate):
    approval = {
        "author": {"__typename": "User", "login": "reviewer"},
        "state": "APPROVED",
        "authorAssociation": "OWNER",
        "commit": {"oid": HEAD},
    }
    checks = [
        {**deepcopy(gate), "name": name, "conclusion": conclusion}
        for name, conclusion in [
            ("Select jobs", "SUCCESS"),
            ("Static checks (Python)", "SUCCESS"),
            ("Static checks (web)", "SUCCESS"),
            ("First tests (python)", "SUCCESS"),
            ("First tests (web)", "SUCCESS"),
            ("Backend quick (repository)", "SUCCESS"),
            ("Printer core quick", "SKIPPED"),
            ("Native kernels", "SKIPPED"),
            ("Frontend checks and packages", "SUCCESS"),
            ("Frontend tests (1/2)", "SUCCESS"),
            ("Frontend tests (2/2)", "SUCCESS"),
            ("Real-browser smoke", "SUCCESS"),
            ("Viewer in a real browser", "SUCCESS"),
            ("Installation harness", "SKIPPED"),
            ("Restore between installations (1/2)", "SUCCESS"),
            ("Restore between installations (2/2)", "SUCCESS"),
            ("Browser extension", "SKIPPED"),
        ]
    ]
    commit = {
        "oid": HEAD,
        "statusCheckRollup": {
            "state": "SUCCESS",
            "contexts": connection(*checks, gate),
        },
    }
    return dict(
        state="OPEN",
        isDraft=False,
        isCrossRepository=False,
        baseRefName="main",
        baseRefOid=BASE,
        headRefOid=HEAD,
        changedFiles=1,
        mergeStateStatus="CLEAN",
        mergeable="MERGEABLE",
        author={"login": "author"},
        reviewDecision=None,
        reviewRequests={"totalCount": 0},
        reviewThreads=connection(),
        latestReviews=connection(approval),
        commits=connection({"commit": commit}),
    )


@pytest.fixture
def policy(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    return runpy.run_path(str(SCRIPT))


class TestCandidateReview:
    def test_accepts_the_complete_scoped_workflow(self, policy, pr):
        checks = pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]
        checks["nodes"].reverse()
        assert policy["ready"](pr, BASE, HEAD, WORKFLOW)

    @pytest.mark.parametrize(
        "change",
        [
            "gate-only",
            "missing",
            "extra",
            "duplicate",
            "other-run",
            "other-workflow",
            "untrusted",
            "missing-run",
            "selected-skip",
            "not-selected-failure",
            "partial",
            "pending",
        ],
    )
    def test_requires_the_exact_check_set(self, policy, pr, change):
        contexts = pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]
        nodes = contexts["nodes"]
        shard = next(c for c in nodes if c["name"] == "Frontend tests (2/2)")
        run = shard["checkSuite"]["workflowRun"]
        if change == "gate-only":
            contexts["nodes"] = nodes[-1:]
        elif change == "missing":
            nodes.remove(shard)
        elif change == "extra":
            nodes.append({**shard, "name": "unknown"})
        elif change == "duplicate":
            nodes.append(shard)
        elif change == "other-run":
            run["databaseId"] += 1
        elif change == "other-workflow":
            run["workflow"]["databaseId"] += 1
        elif change == "untrusted":
            shard["checkSuite"]["app"]["databaseId"] += 1
        elif change == "missing-run":
            run["databaseId"] = None
        elif change == "selected-skip":
            shard["conclusion"] = "SKIPPED"
        elif change == "not-selected-failure":
            next(c for c in nodes if c["name"] == "Native kernels")["conclusion"] = (
                "FAILURE"
            )
        elif change == "partial":
            contexts["pageInfo"]["hasNextPage"] = True
            with pytest.raises(ValueError, match="partial result"):
                policy["ready"](pr, BASE, HEAD, WORKFLOW)
            return
        else:
            shard["status"] = "IN_PROGRESS"

        assert not policy["ready"](pr, BASE, HEAD, WORKFLOW)

    @pytest.mark.parametrize(
        "change",
        [
            dict(isCrossRepository=True),
            dict(isDraft=True),
            dict(mergeable="CONFLICTING"),
            dict(baseRefOid=HEAD),
            dict(headRefOid=BASE),
            dict(changedFiles=2),
            dict(reviewThreads=connection({"isResolved": False})),
            dict(latestReviews=connection()),
            dict(reviewRequests={"totalCount": 1}),
            dict(reviewDecision="CHANGES_REQUESTED"),
        ],
    )
    def test_blocks_unreviewed_state(self, policy, pr, change):
        assert not policy["ready"]({**pr, **change}, BASE, HEAD, WORKFLOW)

    def test_refuses_partial_results(self, policy, pr):
        pr["reviewThreads"]["pageInfo"]["hasNextPage"] = True
        with pytest.raises(ValueError, match="partial result"):
            policy["ready"](pr, BASE, HEAD, WORKFLOW)

    def test_rejects_unaffiliated_approval(self, policy, pr):
        pr["latestReviews"]["nodes"][0]["authorAssociation"] = "NONE"
        assert not policy["ready"](pr, BASE, HEAD, WORKFLOW)

    def test_keeps_unknown_dialog_intents_in_review(self, policy):
        change = dict(
            filename="frontend/src/features/library/url.ts",
            status="modified",
            additions=1,
            deletions=0,
            patch='+  params.delete("newCollection");',
        )
        assert policy["scope"]([change]) is None

    def test_requires_approval_on_head(self, policy, pr):
        pr["latestReviews"]["nodes"][0]["commit"]["oid"] = BASE
        assert not policy["ready"](pr, BASE, HEAD, WORKFLOW)

    @pytest.mark.parametrize(
        "result", ["FAILURE", "CANCELLED", "SKIPPED", "NEUTRAL", None]
    )
    def test_blocks_unsuccessful_gate(self, policy, pr, gate, result):
        gate["conclusion"] = result
        assert not policy["ready"](pr, BASE, HEAD, WORKFLOW)

    def test_rejects_another_workflow(self, policy, pr):
        assert not policy["ready"](pr, BASE, HEAD, WORKFLOW + 1)

    def test_matches_library_label(self, policy):
        label = dict(
            filename="frontend/src/locales/en.json",
            status="modified",
            additions=1,
            deletions=1,
            patch='-  "nav.vault": "Libray",\n+  "nav.vault": "Library",',
        )
        assert policy["scope"]([label]) == "Library label"

    @pytest.mark.parametrize(
        "path",
        [
            ".github/workflows/ci.yml",
            "frontend/tests/e2e-real/exploration/library.spec.ts",
            "backend/app/core/security.py",
            "frontend/src/features/library/url.ts",
        ],
    )
    def test_blocks_arbitrary_logic(self, policy, path):
        change = dict(
            filename=path,
            status="modified",
            additions=1,
            deletions=0,
            patch="+approve();",
        )
        assert policy["scope"]([change]) is None

    @pytest.mark.parametrize("moved", [False, True])
    def test_observes_without_writing(self, tmp_path: Path, pr, moved):
        gh = tmp_path / "gh"
        gh.write_text("""#!/bin/sh
    set -eu
    test "$1" = api
    case "$2" in
      repos/xiao-villamor/PrintStash/actions/workflows/ci.yml) cat workflow ;;
      graphql)
        case "$*" in *mutation*) exit 12 ;; esac
        if test -f seen; then cat second; else touch seen; cat first; fi ;;
      repos/xiao-villamor/PrintStash/pulls/42/files?per_page=2) cat files ;;
      *) exit 13 ;;
    esac
    """)
        gh.chmod(0o700)
        for name in ["first", "second"]:
            if name == "second" and moved:
                pr["headRefOid"] = BASE
            (tmp_path / name).write_text(
                json.dumps({"data": {"repository": {"pullRequest": pr}}})
            )
        (tmp_path / "workflow").write_text(json.dumps({"id": WORKFLOW}))
        change = dict(
            filename="frontend/src/features/library/url.ts",
            status="modified",
            additions=1,
            deletions=0,
            patch='+  if (createCollectionRequested) params.delete("newCollection");',
        )
        (tmp_path / "files").write_text(json.dumps([change]))
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "42", BASE, HEAD],
            cwd=tmp_path,
            env={"PATH": f"{tmp_path}:{os.defpath}"},
            capture_output=True,
            text=True,
        )
        if moved:
            assert result.returncode == 1 and "Manual review required" in result.stderr
        else:
            assert (
                result.returncode == 0
                and "Library dialog consumption candidate" in result.stdout
            )
