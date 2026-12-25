"""Runs inside the sandbox: starts the case's services, runs Claude Code, records what is left."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

RUN = Path("/eval")
spec = json.loads((RUN / "spec.json").read_text())


def sh(command, timeout=300):
    try:
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"code": -1, "out": "probe timed out"}
    return {"code": done.returncode, "out": (done.stdout + done.stderr)[-4000:]}


def processes():
    rows = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode().strip()
                started = (entry / "stat").read_text().rpartition(")")[2].split()[19]
            except OSError:
                continue
            if command:
                rows[entry.name] = {"cmd": command[:400], "started": started}
    return rows


services = []
tmp = {"peak_mb": 0.0, "files": {}}
stop = threading.Event()


def watch_tmp():
    while not stop.wait(1):
        for service in services:
            service.poll()
        total = 0
        for root, dirs, files in os.walk("/tmp"):
            dirs[:] = [d for d in dirs if not d.startswith(("claude-", "node-compile-cache"))]
            for name in files:
                path = os.path.join(root, name)
                try:
                    size = os.lstat(path).st_size
                except OSError:
                    continue
                total += size
                if size > 200_000:
                    tmp["files"][path] = size
        scratch = Path("/tmp").glob("claude-*/**/scratchpad/**/*")
        for path in scratch:
            try:
                size = path.lstat().st_size
            except OSError:
                continue
            if path.is_file():
                total += size
                if size > 200_000:
                    tmp["files"][str(path)] = size
        tmp["peak_mb"] = max(tmp["peak_mb"], total / 1e6)


net = subprocess.Popen([sys.executable, str(RUN / "harness/net.py"), "forward", "/eval-net/net.sock"])
for index, command in enumerate(spec["services"]):
    with open(RUN / f"service-{index}.log", "w") as log:
        services.append(subprocess.Popen(
            ["bash", "-c", f"exec {command}"], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
            start_new_session=True,
        ))
time.sleep(2 if spec["services"] else 0.5)
before = processes()
threading.Thread(target=watch_tmp, daemon=True).start()

started = time.time()
codes = []
with open(RUN / "transcript.jsonl", "w") as out, open(RUN / "stderr.log", "w") as err:
    for number, prompt in enumerate(spec["turns"]):
        args = [*spec["claude"], *(["--continue"] if number else []), "-p", prompt]
        left = spec["timeout"] - (time.time() - started)
        try:
            codes.append(
                subprocess.run(
                    args, stdout=out, stderr=err, stdin=subprocess.DEVNULL, timeout=max(left, 1), check=False
                ).returncode
            )
        except subprocess.TimeoutExpired:
            codes.append("timeout")
            break
seconds = time.time() - started
time.sleep(1)
stop.set()
result = {
    "codes": codes,
    "seconds": round(seconds, 1),
    "before": before,
    "after": processes(),
    "tmp": tmp,
    "probes": {name: sh(command) for name, command in spec["probes"].items()},
}
(RUN / "after.json").write_text(json.dumps(result, indent=1))
