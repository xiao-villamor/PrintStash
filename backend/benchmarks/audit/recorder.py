"""Record every HTTP request of a running app with its SQL, timing and plans.

``install(path)`` wraps ``FastAPI.__call__`` and listens on the SQLAlchemy
engine. Each finished request appends one JSON line to ``path``. Bound
parameter values are never recorded. A read's plan is computed once per
distinct statement shape and shared by its repeats, and the first
application frame of each statement is kept so a finding points at code.
"""

from __future__ import annotations

import inspect
import json
import sqlite3
import threading
import time
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.engine import Engine

from benchmarks.audit.analysis import normalise

_APP = Path(__file__).resolve().parents[2] / "app"
_active: ContextVar[list | None] = ContextVar("audit_statements", default=None)
_write_lock = threading.Lock()


def _caller() -> list[str]:
    stack = []
    frame = inspect.currentframe()
    while frame is not None:
        path = Path(frame.f_code.co_filename)
        if path.is_relative_to(_APP):
            stack.append(f"app/{path.relative_to(_APP)}:{frame.f_lineno}")
            if len(stack) == 3:
                break
        frame = frame.f_back
    return stack


def _plan(conn, statement, parameters, executemany):
    dialect = conn.dialect.name
    if executemany or not statement.lstrip().upper().startswith(("SELECT", "WITH")):
        return None
    cursor = conn.connection.cursor()
    try:
        if dialect == "sqlite":
            rows = cursor.execute("EXPLAIN QUERY PLAN " + statement, parameters)
            return [r[3] for r in rows]
        if dialect == "postgresql":
            cursor.execute("SAVEPOINT audit_plan")
            try:
                cursor.execute("EXPLAIN " + statement, parameters)
                return [r[0] for r in cursor.fetchall()]
            except conn.dialect.dbapi.Error:
                cursor.execute("ROLLBACK TO SAVEPOINT audit_plan")
                return None
            finally:
                cursor.execute("RELEASE SAVEPOINT audit_plan")
    except sqlite3.Error:
        return None
    finally:
        cursor.close()
    return None


def install(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    original = FastAPI.__call__
    plans: dict[str, list[str] | None] = {}

    @wraps(original)
    async def record(app, scope, receive, send):
        if scope["type"] != "http" or _active.get() is not None:
            return await original(app, scope, receive, send)
        calls: list[dict] = []
        token = _active.set(calls)
        status = 500
        size = 0
        started = time.perf_counter()

        async def observe(message):
            nonlocal status, size
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                size += len(message.get("body", b""))
            await send(message)

        try:
            return await original(app, scope, receive, observe)
        finally:
            _active.reset(token)
            route = scope.get("route")
            if route is not None:
                line = json.dumps(
                    {
                        "method": scope["method"],
                        "route": getattr(route, "path", "<mounted>"),
                        "path": scope["path"],
                        "query": scope.get("query_string", b"").decode(),
                        "status": status,
                        "ms": (time.perf_counter() - started) * 1000,
                        "bytes": size,
                        "statements": calls,
                    }
                )
                with _write_lock, path.open("a") as out:
                    out.write(line + "\n")

    def before(conn, cursor, statement, parameters, context, executemany):
        calls = _active.get()
        if calls is None:
            return
        shape = normalise(statement)
        if shape not in plans:
            plans[shape] = _plan(conn, statement, parameters, executemany)
        plan = plans[shape]
        call = {"sql": statement, "stack": _caller(), "plan": plan, "ms": 0.0}
        calls.append(call)
        context._audit_call = call
        context._audit_started = time.perf_counter()

    def after(conn, cursor, statement, parameters, context, executemany):
        call = getattr(context, "_audit_call", None)
        if call is not None:
            call["ms"] = (time.perf_counter() - context._audit_started) * 1000

    FastAPI.__call__ = record
    event.listen(Engine, "before_cursor_execute", before)
    event.listen(Engine, "after_cursor_execute", after)
