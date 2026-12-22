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

## Options of `start`

| Option    | Effect                                                                                                                                                                                                                                                           |
| --------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `admin`   | The first administrator. `null` leaves the installation unconfigured, as `--unconfigured` does.                                                                                                                                                                  |
| `env`     | Extra environment of the backend, kept by every reset. Anything it points outside the installation, such as a database, a bucket or a folder, is not reset or cleaned.                                                                                           |
| `vault`   | The absolute path at which the backend sees its data, through a private mount. Several installations can use the same path without sharing files, as a backup and its receiver need. The harness creates that directory, leaves it empty and does not remove it. |
| `printer` | Extra arguments of the printer emulator, kept by every reset, such as `--start-reply=lost-after-start`, `--report-fault=late` or `--spool-grams=100`. `python -m printstash_core_testkit.mock_printer --help` lists them.                                        |
| `signal`  | Cancels the start and cleans.                                                                                                                                                                                                                                    |

`observe(home, { admin })` needs `admin` when the journey configured the installation
itself or changed that password. It reads at most 100 finished Jobs, so count a longer
history through the API.

`stop(home, services)` ends services and keeps what they stored. `resume(home, services)`
starts them again at the same addresses. Without `services` both act on all three. Stop
`emulator` to switch the printer off. `restart(home)` stops and resumes the backend.
A resumed backend is a new process that first runs `python -m app.db.migrate`, as every start
of the container does. If that fails it does not serve, and the error shows why. `start` and
`reset` do not repeat it, because their database is a copy of one that step has just made. A
restart requested through the API only replaces the server, without a migration.
`printerCommands(home)` reads what the printer received, even while the backend is stopped.

`start` refuses a directory that is in use, that another start has just taken, or that is
inside another installation. A check of a service reads its port before the processes, so a
server that begins to listen meanwhile is found late and never taken for a foreign one. `reset` refuses an installation whose `data`, `tmp` or logs
were replaced by links, because it would empty what they point at.

## Use it in a spec

[journey.ts](journey.ts) has the shared steps. `session` signs in and then uploads, edits
or waits for a Job as an administrator. `leaveTraces` fills an installation with one of
each thing a reset removes. `finish` cleans, and after a failed test it first attaches the
state of the services, their logs and, after killing them, every file of the `data` folder.

```ts
const test = base.extend<{ installation: Installation }>({
  installation: async ({}, provide, info) => {
    const home = info.outputPath("installation");
    try {
      await provide(await start(home));
    } finally {
      await finish(home, info);
    }
  },
});
```

Call `finish` from a fixture or an `afterAll` hook, never from the body of a test.
Playwright abandons the body of an interrupted test, so its `finally` never runs and the
services would go on.

## How a reset stays clean

A running server is never reused. Its settings, signing secret, caches and background
work belong to the database it opened. [fork_server.py](../../../../backend/tests/fork_server.py)
keeps an interpreter that only imported the application, and each reset forks a new
server from it onto a new copy of the database. Use `--isolated` to confirm a failure:
it replaces every process. A reset does the same by itself when the sources changed.

Each copy of the database also gets an identity of its own. Edit tags carry it, so a tag
from another installation or from before the reset is refused with 412.

`start` and `reset` refuse to run while `backend/.env` exists, because it could name a
database outside the installation. `reset` and `clean` only delete in a directory that has
the harness's mark, `.printstash-harness`. It is written once and apart from the record,
which changes with every reset, so `clean` also recovers from a damaged record. Both
follow links to the real directory, because services are found by the home they started with.

Close browser contexts before a reset. Their cookies and open pages belong to the
previous run, and the server rejects that session. Read `diagnose` first too, because a reset empties the logs.

The migrated database and web bundle are built once per content of their sources under
`../.harness/`, read-only. A cancelled build can leave its directory there, and the next
build removes it. A new migration head is a new template. Delete the directory
to reclaim space while no installation runs.

`pnpm test:e2e:harness` tests the harness itself, on every pull request too. One test
signs in through Chromium. Add `--grep-invert "browser session"` to run without a browser.
