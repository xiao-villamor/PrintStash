"""Forward one PrintStash runner invocation over an operator-mounted Unix socket."""

import argparse
import json
import os
import socket
import sys
import tempfile
from pathlib import Path

from . import wire
from .cli import Operation
from .errors import Code
from .files import json_object, publish, read_regular


def _endpoint(config: Path) -> str:
    if not config.is_absolute():
        raise ValueError("Use an absolute client configuration path")
    data = json_object(read_regular(config, 4096), "socket configuration")
    path = data.get("socket")
    if set(data) != {"socket"} or not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Configure one local socket")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "operation",
        type=Operation,
        choices=(Operation.CATALOG, Operation.VALIDATE, Operation.SLICE),
    )
    args = parser.parse_args()
    os.umask(0o077)
    work = Path.cwd()
    try:
        with (
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection,
            tempfile.TemporaryDirectory(dir=work) as private,
        ):
            connection.settimeout(10)
            connection.connect(_endpoint(args.config))
            wire.send_request(connection, args.operation, work)
            connection.settimeout(125)
            status, reply = wire.receive_result(
                connection, args.operation, Path(private)
            )
            if status == 0 and args.operation is Operation.SLICE:
                publish(Path(private), work)
    except (ValueError, OSError) as exc:
        code = Code.TIMEOUT if isinstance(exc, TimeoutError) else Code.UNAVAILABLE
        print(
            json.dumps(
                {
                    "code": code,
                    "error": "Check the local slicing service, mount and permissions",
                }
            )
        )
        return 1
    sys.stdout.buffer.write(reply)
    return status
