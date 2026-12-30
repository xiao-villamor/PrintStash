#!/usr/bin/env bash
#
# Test lanes. Ordinary lanes are a directory (the tier) plus, at most, a resource
# marker. The release-blocking `critical` lane is the one explicit cross-tier
# quality gate, selected by marker rather than a filename heuristic.
# `./scripts/test.sh --help` prints the table below.
set -euo pipefail

usage() {
  cat <<'EOF'
usage: ./scripts/test.sh [lane] [pytest arguments...]

Lanes
  pr         unit + integration + contract + E2E + repo, once, without slow
             or container-backed tests. An unmarked request for a service fails.
             The required PR gate.
  fast       tests/unit + tests/integration, minus `slow`.        (default)
             The feature loop: real SQLite, real routers, no sockets.
  contract   tests/contract — our clients against contract-enforcing fakes
             over a real loopback socket. Needs no external services; the
             container-backed provider contracts run in `full`.
  e2e        tests/e2e — the whole app over ASGITransport plus the fakes.
  image      final-image transport and HTTP backup/restore contracts.
             --image TAG --variant full|lite; requires an already built image.
  critical   release-blocking workflows across integration, contract and E2E.
             Includes real remote providers and therefore needs Docker.
  full       everything, including `slow`, minus the coverage gate and `scale`.
  scale      wall-clock budgets with a library seeded at the supported size
             (25,000 collections, 100,000 Models). Deep CI runs it on manual dispatch;
             every other lane deselects it. Deterministic scaling checks run
             in `pr` (tests/repo/test_read_scaling.py).
  analytics-scale  monthly reports and telemetry series.
             Deep CI runs it on native AMD64 and ARM64.
  full-ordinary  full-suite tests without container resource markers.
             A separate CI phase; includes slow tests.
  full-resources full-suite container resource tests, serially.
             A separate CI phase; each real service starts once.
             PRINTSTASH_TEST_RESOURCE_EXPRESSION narrows CI resource shards.
  coverage   `full` under branch coverage, then the coverage gate: aggregate
             regression floor plus a per-module floor (tests/repo/test_coverage_floors.py).
             Writes term-missing, .coverage-html/index.html and coverage.json.
             Deep CI runs this lane on manual dispatch.
  affected   `--testmon`: only tests whose executed lines changed. Seed it with
             one full run first, and never use it as the only pre-merge gate.
  serial     `full` without xdist. For debugging an ordering or state bug.

Anything after the lane goes to pytest, so a path or `-k` still works:
  ./scripts/test.sh fast tests/unit/modules/media/test_gcode_parser.py
  ./scripts/test.sh full -k "trash and not slow" -x

A parallel lane starts as many workers as the selection and the host allow: none
for one file, and fewer while other work keeps the host busy. CI takes every core.
Add `-n 4` to choose the count yourself.

Outside CI, the second run of a single file takes about a second and a half instead of
six: it starts from a process that already imported the application and reloads it when
its code changes. PRINTSTASH_TEST_WARM=0 turns that off. Longer runs wait for a turn, so
that several checkouts do not slow each other down (scripts/heavy.py).

Coverage is measured with branches on, so a guard clause whose false path never
runs counts as half-covered rather than covered. Read the gap three ways:

  ./scripts/test.sh coverage              # the gate, plus term-missing
  open .coverage-html/index.html          # per-line, per-branch, clickable
  ./scripts/test.sh coverage tests/integration/modules/library/test_trash.py
                                          # one module's own contribution

The `postgres`- and `s3`-marked subsets run against a real PostgreSQL and a real
SeaweedFS, started as containers for the run (see backend/tests/containers.py).
`full` therefore needs Docker running and stops with a message if it is not —
skipping them would report a green run that verified none of them. `fast` needs
nothing.
EOF
}

lane="${1:-fast}"
if (( $# > 0 )); then
  shift
fi

case "$lane" in
  -h|--help|help)
    usage
    exit 0
    ;;
esac

pytest_args=("$@")
has_target=false
for arg in "${pytest_args[@]:-}"; do
  if [[ "$arg" == *::* || -e "$arg" ]]; then
    has_target=true
    break
  fi
done

# Preserve work-stealing for the ordinary suite: coverage floors and tests with
# module-level state rely on the scheduling CI has historically exercised. The
# default full/coverage lanes run container-backed contracts in a second, serial
# pass so every service starts once rather than once per xdist worker.
# Full-host native budget measurements also run serially: independent test
# vaults do not share admission credits with the other xdist workers.
parallel=(-n auto --dist worksteal)
# A scale job runs one benchmark at a time. Four Deep CI matrix jobs provide
# parallelism across runners; sharing one runner across seeded 100k-Model
# databases exhausted the 30-minute job cap without a test result.
resource_expression="postgres or s3 or remote_storage or bgcode or native_host"
non_resource_expression="not postgres and not s3 and not remote_storage and not bgcode and not native_host"
# Timed at the supported library size; only its own lane selects it.
not_scale="not scale"
report_only=(-o faulthandler_exit_on_timeout=false)
name_each_test=(-vv)

# `${a[@]+"${a[@]}"}` rather than `"${a[@]}"` everywhere below. bash 3.2 — still
# the default shell on macOS — treats `"${empty[@]}"` under `set -u` as an unbound
# variable and aborts, so every lane died on its own `exec` line whenever the
# caller passed no extra pytest arguments, which is exactly how
# `./scripts/test.sh coverage` is documented to be run. CI is bash 5, where the
# same expansion is legal, which is why it stayed hidden. The `+` form expands to
# nothing at all when the array is empty, on both.

# Prepend the lane's paths only when the caller did not name a target of their own.
lane_paths=()
add_paths() {
  if [[ "$has_target" == false ]]; then
    lane_paths=("$@")
  fi
}

# Outside CI, one test file runs in a process that already imported the application,
# and a longer run waits for its turn on the host. See scripts/warm_pytest.py.
run_tests() {
  if [[ -n "${CI:-}" || ! -x .venv/bin/python ]]; then
    exec uv run pytest "$@"
  fi
  exec .venv/bin/python scripts/warm_pytest.py run -- "$@"
}

case "$lane" in
  pr)
    add_paths tests/unit tests/integration tests/contract tests/e2e tests/repo
    export PRINTSTASH_TEST_NO_EXTERNAL=1
    run_tests "${parallel[@]}" -m "not slow and not coverage_gate and $not_scale and $non_resource_expression" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  image)
    exec uv run python -m tests.e2e.runtime_image "${pytest_args[@]}"
    ;;
  fast)
    add_paths tests/unit tests/integration
    export PRINTSTASH_TEST_NO_EXTERNAL=1
    run_tests "${parallel[@]}" -m "not slow and not coverage_gate and $not_scale and $non_resource_expression" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  contract)
    add_paths tests/contract
    export PRINTSTASH_TEST_NO_EXTERNAL=1
    run_tests "${parallel[@]}" -m "not coverage_gate and $not_scale and $non_resource_expression" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  e2e)
    add_paths tests/e2e
    run_tests "${parallel[@]}" -m "not coverage_gate and $not_scale" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  critical|critical-release)
    require_results=""
    if [[ "$lane" == critical-release ]]; then
      require_results=1
    fi
    if [[ "$has_target" == true ]]; then
      run_tests "${parallel[@]}" -m "critical and not coverage_gate and $not_scale" "${pytest_args[@]}" ${require_results:+--critical-suite=all}
    fi
    uv run pytest "${parallel[@]}" -m "critical and not coverage_gate and $not_scale and $non_resource_expression" tests ${pytest_args[@]+"${pytest_args[@]}"} ${require_results:+--critical-suite=ordinary}
    exec uv run pytest -m "critical and ($resource_expression)" tests ${pytest_args[@]+"${pytest_args[@]}"} ${require_results:+--critical-suite=resources}
    ;;
  full-ordinary)
    add_paths tests
    run_tests "${parallel[@]}" -m "not coverage_gate and $not_scale and $non_resource_expression" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  full-resources)
    add_paths tests
    selection="${PRINTSTASH_TEST_RESOURCE_EXPRESSION:-$resource_expression}"
    exec uv run pytest "${name_each_test[@]}" -m "($selection) and not coverage_gate and $not_scale" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  full)
    add_paths tests
    if [[ "$has_target" == true ]]; then
      run_tests "${parallel[@]}" -m "not coverage_gate and $not_scale" ${pytest_args[@]+"${pytest_args[@]}"}
    fi
    uv run pytest "${parallel[@]}" -m "not coverage_gate and $not_scale and $non_resource_expression" tests ${pytest_args[@]+"${pytest_args[@]}"}
    exec uv run pytest -m "$resource_expression" tests ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  coverage)
    # Two invocations on purpose. The gate reads `coverage.json`, and that file is
    # only written when the run it measures has finished — so a gate collected into
    # the measured run could only ever read the *previous* run's numbers, which is
    # how a coverage check passes on a report that predates the change it was meant
    # to judge. Hence `not coverage_gate` on the measured pass, and a second, tiny
    # pass that runs nothing else.
    add_paths tests
    if [[ "$has_target" == true ]]; then
      uv run pytest "${parallel[@]}" -m "not coverage_gate and $not_scale" \
        --cov --cov-report=term-missing --cov-report=json --cov-report=html \
        ${pytest_args[@]+"${pytest_args[@]}"}
    else
      uv run pytest "${parallel[@]}" -m "not coverage_gate and $not_scale and $non_resource_expression" \
        --cov --cov-report= tests ${pytest_args[@]+"${pytest_args[@]}"}
      uv run pytest -m "$resource_expression" --cov --cov-append \
        --cov-report=term-missing --cov-report=json --cov-report=html \
        tests ${pytest_args[@]+"${pytest_args[@]}"}
    fi
    echo
    echo "HTML report: $(pwd)/.coverage-html/index.html"
    echo
    exec uv run pytest tests/repo/test_coverage_floors.py -q --no-cov -p no:randomly
    ;;
  affected)
    add_paths tests
    run_tests "${parallel[@]}" -m "not coverage_gate and $not_scale" --testmon-forceselect ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  serial)
    add_paths tests
    exec uv run pytest "${name_each_test[@]}" -m "not coverage_gate and $not_scale" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  scale)
    add_paths tests/repo/test_read_scale_budgets.py
    export PRINTSTASH_TEST_NO_EXTERNAL=1
    exec uv run pytest "${report_only[@]}" -m "scale" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  analytics-scale)
    add_paths tests/repo/test_analytics_scale_budgets.py
    exec uv run pytest "${report_only[@]}" -m "scale" ${lane_paths[@]+"${lane_paths[@]}"} ${pytest_args[@]+"${pytest_args[@]}"}
    ;;
  *)
    echo "unknown lane: $lane" >&2
    echo >&2
    usage >&2
    exit 2
    ;;
esac
