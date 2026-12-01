"""Opt-in pytest recorder for synthetic HTTP requests and SQLite query plans.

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

from fastapi.routing import APIRoute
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
    original = APIRoute.get_route_handler

    @wraps(original)
    def get_route_handler(route):
        handler = original(route)

        @wraps(handler)
        async def record(request):
            calls = []
            token = _active.set(calls)
            status = "exception"
            try:
                response = await handler(request)
                status = str(response.status_code)
                return response
            finally:
                _active.reset(token)
                key = f"{request.method} {route.path} {route.endpoint.__module__}.{route.endpoint.__qualname__} {status}"
                entry = records.setdefault(
                    key, {"requests": 0, "max_statements": 0, "queries": {}}
                )
                entry["requests"] += 1
                entry["max_statements"] = max(entry["max_statements"], len(calls))
                entry["queries"].update(calls)

        return record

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
        if (
            conn.dialect.name == "sqlite"
            and not executemany
            and statement.lstrip().upper().startswith(("SELECT", "WITH"))
        ):
            extra = conn.connection.cursor()
            try:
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
        calls.append((statement, {"stack": stack, "plan": plan}))

    def finish():
        APIRoute.get_route_handler = original
        event.remove(Engine, "before_cursor_execute", before_execute)
        directory = Path(config.getoption("--route-queries"))
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"routes-{os.getpid()}.json").write_text(json.dumps(records))

    APIRoute.get_route_handler = get_route_handler
    event.listen(Engine, "before_cursor_execute", before_execute)
    config.add_cleanup(finish)
