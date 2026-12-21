"""Read-only triage for small, independently approved PrintStash corrections."""

import argparse
import json
import re
import subprocess
import sys

REPO = "xiao-villamor/PrintStash"
QUERY = """
query($number:Int!) {
  repository(owner:"xiao-villamor",name:"PrintStash") {
    pullRequest(number:$number) {
      changedFiles state isDraft isCrossRepository baseRefName baseRefOid headRefOid
      mergeStateStatus mergeable reviewDecision author {__typename login}
      reviewRequests(first:1) {totalCount}
      reviewThreads(first:100) {pageInfo{hasNextPage} nodes{isResolved}}
      latestReviews(first:100) {pageInfo{hasNextPage} nodes{state authorAssociation author{__typename login} commit{oid}}}
      commits(last:1) {nodes{commit{oid statusCheckRollup{
        state contexts(first:100){pageInfo{hasNextPage} nodes{
          __typename
          ... on CheckRun {name status conclusion checkSuite {app {databaseId} workflowRun {event workflow {databaseId}}}}
        }}
      }}}}
    }
  }
}
"""


def scope(files: list[dict]) -> str | None:
    if len(files) != 1 or files[0]["status"] != "modified":
        return None
    change = files[0]
    lines = change.get("patch", "").splitlines()
    added = [line[1:].strip() for line in lines if line.startswith("+")]
    removed = [line[1:].strip() for line in lines if line.startswith("-")]
    if (
        len(added) != 1
        or change["additions"] != 1
        or change["deletions"] != len(removed)
    ):
        return None
    if (
        change["filename"] == "frontend/src/locales/en.json"
        and len(removed) == 1
        and added[0] == '"nav.vault": "Library",'
        and re.fullmatch(r'"nav.vault": "[a-zA-Z]{5,9}",', removed[0])
    ):
        return "Library label"
    if (
        change["filename"] == "frontend/src/features/library/url.ts"
        and not removed
        and added[0] == 'if (createCollectionRequested) params.delete("newCollection");'
    ):
        return "Library dialog consumption"
    return None


def complete(connection: dict) -> list:
    if connection["pageInfo"]["hasNextPage"] is not False:
        raise ValueError("partial result")
    return connection["nodes"]


def ready(pr: dict, base: str, head: str, workflow: int) -> bool:
    if not (
        pr["state"] == "OPEN"
        and pr["isDraft"] is False
        and pr["isCrossRepository"] is False
        and pr["baseRefName"] == "main"
        and pr["baseRefOid"] == base
        and pr["headRefOid"] == head
        and pr["changedFiles"] == 1
        and pr["mergeStateStatus"] == "CLEAN"
        and pr["mergeable"] == "MERGEABLE"
        and pr["reviewDecision"] in (None, "APPROVED")
        and pr["reviewRequests"]["totalCount"] == 0
        and all(t["isResolved"] is True for t in complete(pr["reviewThreads"]))
    ):
        return False
    reviews = complete(pr["latestReviews"])
    if not reviews or not all(
        review["state"] == "APPROVED"
        and review["commit"]["oid"] == head
        and review["author"]["__typename"] == "User"
        and review["authorAssociation"] in {"OWNER", "MEMBER", "COLLABORATOR"}
        and review["author"]["login"] != pr["author"]["login"]
        for review in reviews
    ):
        return False
    [node] = pr["commits"]["nodes"]
    commit = node["commit"]
    rollup = commit["statusCheckRollup"]
    if commit["oid"] != head or not rollup or rollup["state"] != "SUCCESS":
        return False
    checks = complete(rollup["contexts"])
    if not all(
        c["__typename"] == "CheckRun"
        and c["status"] == "COMPLETED"
        and c["conclusion"] == "SUCCESS"
        for c in checks
    ):
        return False
    gates = [c for c in checks if c["name"] == "PR gate"]
    if len(gates) != 1:
        return False
    suite = gates[0]["checkSuite"]
    return (
        suite["app"]["databaseId"] == 15368
        and suite["workflowRun"]["event"] == "pull_request"
        and suite["workflowRun"]["workflow"]["databaseId"] == workflow
    )


def api(*args: str):
    return json.loads(
        subprocess.check_output(
            ["gh", "api", *args], stderr=subprocess.DEVNULL, timeout=30
        )
    )


def observe(number: int, base: str, head: str) -> str | None:
    def snapshot():
        response = api("graphql", "-F", f"number={number}", "-f", f"query={QUERY}")
        if response.get("errors"):
            raise ValueError("incomplete response")
        return response["data"]["repository"]["pullRequest"]

    workflow = api(f"repos/{REPO}/actions/workflows/ci.yml")["id"]
    first = snapshot()
    if not ready(first, base, head, workflow):
        return None
    candidate = scope(api(f"repos/{REPO}/pulls/{number}/files?per_page=2"))
    if candidate and first == snapshot():
        return candidate
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", type=int)
    parser.add_argument("base", help="Expected main SHA")
    parser.add_argument("head", help="Expected reviewed PR SHA")
    args = parser.parse_args()
    if args.number < 1 or not all(
        re.fullmatch("[a-f0-9]{40}", v) for v in (args.base, args.head)
    ):
        parser.error("Provide a positive PR number and two full commit SHAs.")
    try:
        candidate = observe(args.number, args.base, args.head)
    except (
        OSError,
        subprocess.SubprocessError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
    ):
        sys.exit("Incomplete evidence. Manual review required.")
    if not candidate:
        sys.exit("Manual review required.")
    print(
        f"{candidate} candidate at {args.head}. Verify independent regression and security evidence before any merge."
    )


if __name__ == "__main__":
    main()
