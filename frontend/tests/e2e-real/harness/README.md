# Real installation harness

One owner, [installation.ts](installation.ts), starts a disposable PrintStash with its
own ports, data root, printer emulator and production web bundle. Import its functions
from a spec, or run them from `frontend/`. `<directory>` is new or empty, and the
harness owns it until `clean`.

| Command                                           | What a success proves                                                                                                                               |
| ------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pnpm harness start <directory> [--unconfigured]` | The API, web application and emulator answer from this installation's own processes, and the first administrator can sign in. Prints the addresses. |
| `pnpm harness diagnose <directory>`               | Every service is ready. Otherwise it exits with 1 and names the service, state, port, processes and end of the log.                                 |
| `pnpm harness reset <directory> [--isolated]`     | The same addresses serve a new installation, without users, Models, Jobs, files, sessions or printer commands of the previous run.                  |
| `pnpm harness observe <directory>`                | What the public API and the emulator report now: users, Models, Jobs, printers, stored bytes and the commands the printer received.                 |
| `pnpm harness clean <directory>`                  | No process, port or file remains. It also recovers from a crash or a cancelled `start`, and can be repeated.                                        |

It needs Linux, `uv sync --locked --extra dev` in `backend/` and `pnpm install` in
`frontend/`. Binary G-code needs a converter: set `VAULT_BGCODE_EXECUTABLE`.

## How a reset stays clean

A running server is never reused. Its settings, signing secret, caches and background
work belong to the database it opened. [fork_server.py](../../../../backend/tests/fork_server.py)
keeps an interpreter that only imported the application, and each reset forks a new
server from it onto a new copy of the database. Use `--isolated` to confirm a failure:
it replaces every process. A reset does the same by itself when the sources changed.

Close browser contexts before a reset. Their cookies and open pages belong to the
previous run, and the server rejects that session. Read `diagnose` first too, because a reset empties the logs.

In a spec, call `clean` from a fixture or an `afterAll` hook. Playwright abandons the
body of an interrupted test, so its `finally` never runs and the services would go on.

The migrated database and web bundle are built once per content of their sources under
`../.harness/`, read-only. A new migration head is a new template. Delete the directory
to reclaim space while no installation runs.

`pnpm test:e2e:harness` tests the harness itself, on every pull request too. One test
signs in through Chromium. Add `--grep-invert "browser session"` to run without a browser.
