"""Opt-in pytest recorder for synthetic HTTP requests and database query plans.

From backend, pass -p benchmarks.database.route_queries --route-queries=DIR to
pytest. Each worker writes a separate JSON file under DIR. Use ignored reports/
for DIR. The recorder omits bound parameter values. It includes error responses.
"""

import inspect
import json
import os
import sqlite3
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.engine import Engine

_APP = Path(__file__).resolve().parents[2] / "app"
_active = ContextVar("route_statements", default=None)


def pytest_addoption(parser):
    parser.addoption(
        "--route-queries", required=True, help="directory for synthetic query traces"
    )


def pytest_configure(config):
    records = {}
    original = FastAPI.__call__
    case_samples = []
    outcomes = {}

    @wraps(original)
    async def record(app, scope, receive, send):
        if scope["type"] not in {"http", "websocket"} or _active.get() is not None:
            return await original(app, scope, receive, send)
        calls = []
        token = _active.set(calls)
        status = "exception"

        async def observe(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = str(message["status"])
            elif message["type"] == "websocket.accept":
                status = "accepted"
            elif message["type"] == "websocket.close" and status != "accepted":
                status = str(message["code"])
            await send(message)

        try:
            return await original(app, scope, receive, observe)
        finally:
            _active.reset(token)
            endpoint = scope.get("endpoint")
            if endpoint is not None:
                method = scope.get("method", "WS")
                path = getattr(scope.get("route"), "path", "<mounted>")
                owner = f"{getattr(endpoint, '__module__', '')}.{getattr(endpoint, '__qualname__', type(endpoint).__name__)}"
                key = f"{method} {path} {owner} {status}"
                entry = records.setdefault(
                    key, {"requests": 0, "max_statements": 0, "queries": {}}
                )
                entry["requests"] += 1
                entry["max_statements"] = max(entry["max_statements"], len(calls))
                entry["queries"].update(calls)
                case = os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" (", 1)[0]
                case_samples.append((case, method, owner, status, len(calls)))

    def before_execute(conn, cursor, statement, parameters, context, executemany):
        calls = _active.get()
        if calls is None:
            return
        stack = []
        frame = inspect.currentframe()
        while frame is not None:
            path = Path(frame.f_code.co_filename)
            if path.is_relative_to(_APP):
                stack.append(f"app/{path.relative_to(_APP)}:{frame.f_lineno}")
            frame = frame.f_back
        plan = None
        read = statement.lstrip().upper().startswith(("SELECT", "WITH"))
        dialect = conn.dialect.name
        if read and not executemany and dialect in {"sqlite", "postgresql"}:
            extra = conn.connection.cursor()
            try:
                if dialect == "postgresql":
                    # An unsupported plan must not poison the test transaction.
                    extra.execute("SAVEPOINT route_plan")
                    try:
                        extra.execute("EXPLAIN " + statement, parameters)
                        plan = [r[0] for r in extra.fetchall()]
                    except conn.dialect.dbapi.Error as error:
                        extra.execute("ROLLBACK TO SAVEPOINT route_plan")
                        plan = [f"plan unavailable ({type(error).__name__})"]
                    finally:
                        extra.execute("RELEASE SAVEPOINT route_plan")
                else:
                    plan = [
                        r[3]
                        for r in extra.execute(
                            "EXPLAIN QUERY PLAN " + statement, parameters
                        )
                    ]
            except sqlite3.Error as error:
                plan = [f"plan unavailable ({type(error).__name__})"]
            finally:
                extra.close()
        calls.append((statement, {"stack": stack, "plan": plan, "dialect": dialect}))

    def finish():
        FastAPI.__call__ = original
        event.remove(Engine, "before_cursor_execute", before_execute)
        directory = Path(config.getoption("--route-queries"))
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"cases-{os.getpid()}.json").write_text(
            json.dumps({"outcomes": outcomes, "requests": case_samples})
        )
        (directory / f"routes-{os.getpid()}.json").write_text(json.dumps(records))

    class Outcomes:
        def pytest_runtest_logreport(self, report):
            if report.when == "call" or report.failed:
                outcomes[report.nodeid] = report.outcome

    config.pluginmanager.register(Outcomes())
    FastAPI.__call__ = record
    event.listen(Engine, "before_cursor_execute", before_execute)
    config.add_cleanup(finish)
