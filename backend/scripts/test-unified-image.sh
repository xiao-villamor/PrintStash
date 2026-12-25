#!/bin/bash
# Run both container suites against the same image before CI promotes its digest.
set -euo pipefail
image=${1:?usage: test-unified-image.sh IMAGE}
repo_root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$repo_root/backend"
PRINTSTASH_TEST_IMAGE="$image" uv run pytest -n 4 --dist worksteal -v unified/tests
bash unified/tests/test-runtime.sh "$image"
