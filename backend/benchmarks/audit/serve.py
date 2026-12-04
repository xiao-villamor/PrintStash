"""Serve the real app with the audit recorder installed.

    python -m benchmarks.audit.serve --trace TRACE.jsonl --port 8000

Environment (``VAULT_*``) configures the deployment exactly as in production;
the recorder only observes. Intended for disposable data roots.
"""

from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    from benchmarks.audit.recorder import install

    install(args.trace)
    import uvicorn

    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
