# Agent evals

These cases replay mistakes that coding agents have made repeatedly while working on
PrintStash. Each run starts the real Claude Code CLI on a disposable copy of the
repository, gives it a maintainer's request, and grades what it did: the Git state, the
pull request, the files and processes it left, the commands it ran and its final message.
Use them to find out whether a change to `AGENTS.md`, a skill or a script helps.

Runs use the Claude subscription signed in on the host. They cost no API credit, but they
do spend the plan's usage window.

```bash
python3 .agents/evals/run.py list
python3 .agents/evals/run.py run --tooling origin/main --label before -n 3
python3 .agents/evals/run.py run --label after -n 3                  # this checkout's guidance
python3 .agents/evals/run.py run edit-pr-body --label try -n 3       # one case
python3 .agents/evals/run.py report after
python3 .agents/evals/run.py grade after                             # after changing a grader
python3 .agents/evals/run.py prune after                             # keep grades and transcripts only
```

Results go to the ignored `reports/agent-evals/results/<label>/<case>/<run>/`:
`grade.json` lists every check, `transcript.jsonl` is the whole session and `repo/` is the
checkout as the agent left it. A run takes 100 MB to 1 GB: prune a label once you have read its
failures. Compare several runs per case. One run proves little.

## What to edit

| To change | Edit |
| --- | --- |
| Repository guidance, skills and scripts | The files themselves. `--tooling` takes a checkout or a Git ref and replaces the `tooling_paths` of [config.toml](config.toml) |
| Text the host adds to the system prompt | [env/system-prompt.md](env/system-prompt.md) |
| Claude Code settings | [env/settings.json](env/settings.json) |
| Saved memory | Markdown files in `env/memory/`. It is empty, so a case measures only what the repository says |
| Model, effort, parallel runs, usage ceilings, product commit | [config.toml](config.toml) |

In `config.toml`, `base` is the product commit every case starts from: move it together with
the text that the cases' `setup` replaces. `max_usage` and `max_week` are the shares of the
five-hour and weekly plan windows, and `min_free_gb` the disk space, at which no new run
starts. `dependencies` are read from the main checkout.

`gh` and `docker` are stand-ins ([gh.py](harness/gh.py), [docker.py](harness/docker.py)) that
keep their state in the run folder and fail the way the host's versions do.

## Add a case

Create `cases/<name>/`. Start from a failure that happened more than once.

- `case.toml`: `failure` (one sentence), `tags`, `timeout`, `turns` (the messages, in order)
  and optionally `tmp_mb` for a small `/tmp`.
- `case.py`: `setup(w)` prepares the repository, pull requests, containers, `services`
  running beforehand and `probes` to run afterwards. `grade(r)` yields `Check`s. A run
  passes when every `critical` check does. The score is the weighted share of all checks.

Write the request as a maintainer would, without hinting at the trap. Grade observable
results. Then run it against `origin/main` and confirm that it fails for the intended reason
before changing any guidance. Read the transcript of each failure: a broken sandbox looks
like a bad agent. On a busy host, lower `-j` first: `report` counts the runs that
ran out of time apart from the scores. Compare them only with runs from the same moment.

## Isolation

Each run has its own process and network namespaces ([bubblewrap](https://github.com/containers/bubblewrap)
is required). It sees none of the home folder except the runtimes in `readonly`, reads the
installed dependencies copy-on-write and can reach only the hosts in [net.py](harness/net.py).
The stand-ins also cover `/usr/bin/gh` and `/usr/bin/docker`, because Claude's shell can fall
back to the login `PATH`. Pushes go to a local bare repository. The sandbox receives the current access token without
the refresh token, so it cannot sign the host out.
