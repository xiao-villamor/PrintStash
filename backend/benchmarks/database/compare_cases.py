"""Compare ordinary passing API cases run with two synthetic library sizes."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path


def load(directory: Path):
    outcomes, requests = {}, defaultdict(list)
    for path in sorted(directory.glob("cases-*.json")):
        data = json.loads(path.read_text())
        # The xdist controller also receives every log report but handles no HTTP.
        if not data["requests"]:
            continue
        for case, outcome in data["outcomes"].items():
            if case in outcomes:
                raise ValueError(
                    f"{case} occurs twice; use one clean directory per run"
                )
            outcomes[case] = outcome
        for case, method, owner, status, count in data["requests"]:
            requests[case].append((method, owner, status, count))
    if not outcomes:
        raise ValueError(f"No recorded cases under {directory}")
    return outcomes, requests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("small", type=Path)
    parser.add_argument("large", type=Path)
    args = parser.parse_args()
    small, first = load(args.small)
    large, second = load(args.large)
    both = {
        key for key, result in small.items() if result == large.get(key) == "passed"
    }
    totals = defaultdict(Counter)
    growth = []
    observed = set()
    for case in sorted(both):
        a, b = first[case], second[case]
        if not a or [r[:3] for r in a] != [r[:3] for r in b]:
            continue
        for (method, owner, status, count), (_, _, _, after) in zip(a, b, strict=True):
            family = owner.removeprefix("app.api.v1.").rpartition(".")[0]
            bucket = totals[family]
            bucket["requests"] += 1
            if status.startswith(("2", "3")) or status == "accepted":
                observed.add((method, owner))
                bucket["successful"] += 1
            if after > count:
                bucket["grew"] += 1
                growth.append(
                    (after - count, count, after, case, method, owner, status)
                )
            elif after < count:
                bucket["fell"] += 1
    print("## Matched HTTP operations across ambient library sizes\n")
    print(
        f"{len(both):,} existing pytest cases passed on both databases. "
        f"{sum(x['requests'] for x in totals.values()):,} requests were comparable by case, method, handler, sequence and response status. "
        f"{len(observed)} handler/method pairs had a successful response or redirect in those matched cases.\n"
    )
    print(
        "| Handler family | Comparable requests | Success / redirect | More SQL | Fewer SQL |\n|---|---:|---:|---:|---:|"
    )
    for family, b in sorted(totals.items()):
        print(
            f"| {family} | {b['requests']} | {b['successful']} | {b['grew']} | {b['fell']} |"
        )
    print("\n### Requests that executed more statements\n")
    for _delta, before, after, case, method, owner, status in sorted(
        growth, reverse=True
    ):
        print(f"- {before} → {after} on {method} {owner} ({status}) in `{case}`")


if __name__ == "__main__":
    main()
