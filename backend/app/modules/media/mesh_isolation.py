"""Run one mesh derivative in a disposable child process.

Mesh loading and rasterising allocate in proportion to attacker-controlled input,
and an estimate of that input is never exact (#259). In the API process a miss
kills every request and, because the derivative is retried, the container with
it. In a child the same miss costs one process: the parent watches the child's
resident memory and a deadline, kills its whole process group when either is
exceeded, and records a failure for that one Artifact.

The child is `mesh_worker`; it streams validated basic outputs before a terminal
frame. The staged wire contract lives in `mesh_protocol`; the legacy one-reply
codec remains here for compatibility. Nothing here
imports trimesh or NumPy, so the parent stays as small as before.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import secrets
import selectors
import shutil
import signal
import stat
import struct
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, replace
from enum import Enum
from pathlib import Path
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING, Any, Final

from printstash_core.mesh.measurements import decode_volume, encode_volume
from printstash_core.mesh.similarity import GeometryError

from app import __file__ as application_file
from app.core.cancellation import OperationCancelled, checkpoint
from app.core.native_settings import settings
from app.modules.media import mesh_policy, native_process, worker_launch
from app.modules.media.fingerprints import (
    FingerprintRecord,
    FingerprintResult,
    FingerprintResultState,
)
from app.modules.media.mesh_contracts import (
    GeometryNotRequested,
    GeometryRefused,
    MeshMeasurements,
    PreviewCoverage,
    ThumbnailFailureReason,
    ThumbnailRequest,
    ThumbnailResult,
    ThumbnailStrategy,
    decode_coverage,
    decode_geometry,
    encode_coverage,
    encode_geometry,
)
from app.modules.media.mesh_facts import FingerprintFailureCode
from app.modules.media.mesh_protocol import (
    BasicOutput,
    FrameDecoder,
    GeometryOutput,
    MeshProtocolError,
    OutputSink,
    PreparedThumbnailOutput,
    ThumbnailOutput,
    ViewsReady,
    ViewsRefused,
)
from app.modules.media.mesh_telemetry import (
    SupervisedReply,
    SupervisionStats,
    WorkerExitCause,
    decode_phase_stats,
    encode_phase_stats,
)
from app.modules.media.native_budget import (
    MIN_NATIVE_MEMORY,
    AnalysisWork,
    GeometryWork,
    MeshSource,
    NativeBudget,
    RasterCodec,
    RasterWork,
    WorkProfile,
    optimistic_step_claim,
    plan_sources,
)
from app.modules.media.native_execution import admission
from app.modules.media.worker_bootstrap import (
    PRIORITY_ENV,
    RESOURCE_EXIT,
    WorkerLifecycle,
    guarded,
    launch_resources,
    reap_descendants,
    terminate_worker,
)
from app.modules.media.worker_bootstrap import command as worker_command
from app.runtime import preparation_runtime
from app.runtime.native_admission import NativePermit, Resources
from app.runtime.native_runtime import current_permit

if TYPE_CHECKING:
    from app.modules.media.thumbnail_handoff import ThumbnailHandoff
    from app.modules.media.thumbnail_packet import PacketDescriptor

REPLY_MAGIC = b"MSH1"
MAX_REPLY_BYTES = 32 * 1024 * 1024
# The warm template already holds the 3MF reader, NumPy and trimesh.
# Geometry-only passes with a full 512 MiB floor can use a fixed startup
# margin instead of requiring half the template size again. Source allocations
# still use the existing per-file claim and the worker's hard ceiling.
_THREE_MF_GEOMETRY_TEMPLATE_HEADROOM = 80 * 1024**2
# Output wakes the supervisor at once; this is only how often it samples the
# worker's memory and looks for a cancel or deadline while the worker is quiet.
# The worker's own address-space limit is the hard ceiling in between.
_POLL_SECONDS = 0.1
# How long the last output a worker streams waits for that worker to exit, so
# it can be published after the native permit is released. From a cover's
# last frame to the permit's release took 60-174 ms for small STL and 3MF
# parts on a loaded host; a worker still alive after this is busy elsewhere.
_HOLD_LAST_OUTPUT_SECONDS = 0.25
# After the reply ends, only the exit status is awaited.
_REAP_POLL_SECONDS = 0.01


class MeshWorkerError(Exception):
    """The child could not produce a result; `reason` says why."""

    def __init__(self, reason: ThumbnailFailureReason) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.supervision: SupervisionStats | None = None


class MeshWorkerCancelled(OperationCancelled):
    """Withdrawal preserves observed parent costs without becoming job failure."""

    def __init__(self, supervision: SupervisionStats) -> None:
        super().__init__()
        self.supervision = supervision


def memory_budget_bytes() -> int:
    """Resident memory one worker may reach before it is killed.

    The same budget the triangle caps are derived from, so a mesh the caps admit
    fits in it; a mesh the caps mis-sized is what the kill is for.
    """
    return native_process.native_capacity().bytes


def pack_value(value: Any) -> Any:
    """JSON-safe form of a fingerprint value that keeps bytes and tuples distinct.

    Fingerprints carry raw descriptor blobs and tuples, which plain JSON would
    drop or flatten. Only these types are allowed: the reply comes from a process
    that has just parsed a hostile file, so the parent decodes data, never code
    (no pickle), and refuses anything it does not recognise.
    """
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, bytes):
        return {"$bytes": base64.b64encode(value).decode("ascii")}
    if isinstance(value, tuple):
        return {"$tuple": [pack_value(item) for item in value]}
    if isinstance(value, list):
        return [pack_value(item) for item in value]
    if isinstance(value, dict):
        if any(not isinstance(key, str) or key.startswith("$") for key in value):
            raise TypeError("unencodable mapping key")
        return {key: pack_value(item) for key, item in value.items()}
    raise TypeError(f"unencodable {type(value).__name__}")


def unpack_value(value: Any) -> Any:
    if isinstance(value, list):
        return [unpack_value(item) for item in value]
    if isinstance(value, dict):
        if len(value) == 1 and "$bytes" in value:
            return base64.b64decode(value["$bytes"], validate=True)
        if len(value) == 1 and "$tuple" in value:
            return tuple(unpack_value(item) for item in value["$tuple"])
        if any(key.startswith("$") for key in value):
            raise ValueError("unknown tag")
        return {key: unpack_value(item) for key, item in value.items()}
    return value


def encode_reply(result: ThumbnailResult) -> bytes:
    image = result.image or b""
    fingerprint = result.fingerprint_result
    header = json.dumps(
        {
            "phase_stats": encode_phase_stats(result.phase_stats),
            "geometry": result.geometry,
            "volume": encode_volume(result.volume),
            "geometry_outcome": encode_geometry(result.geometry_outcome),
            "strategy": result.strategy.value,
            "coverage": encode_coverage(result.coverage),
            "failure_reason": (
                result.failure_reason.value if result.failure_reason else None
            ),
            "duration_ms": result.duration_ms,
            "peak_rss_bytes": result.peak_rss_bytes,
            "has_image": result.image is not None,
            "image_length": len(image),
            "fingerprint": (
                None
                if fingerprint is None
                else {
                    "state": fingerprint.state.value,
                    "failure_code": (
                        fingerprint.failure_code.value
                        if fingerprint.failure_code is not None
                        else None
                    ),
                    "algorithm_version": fingerprint.algorithm_version,
                    "records": [
                        {
                            "component_index": record.component_index,
                            "instance_count": record.instance_count,
                            "values": pack_value(record.values),
                            "instances": [
                                pack_value(item) for item in record.instances
                            ],
                        }
                        for record in fingerprint.records
                    ],
                }
            ),
        },
        allow_nan=False,
    ).encode()
    return REPLY_MAGIC + struct.pack("!I", len(header)) + header + image


def decode_reply(payload: bytes) -> ThumbnailResult:
    """Rebuild the result, treating anything malformed as a failed worker."""
    try:
        if payload[:4] != REPLY_MAGIC:
            raise ValueError("magic")
        (header_length,) = struct.unpack("!I", payload[4:8])
        header = json.loads(payload[8 : 8 + header_length])
        image_length = header["image_length"]
        image = payload[8 + header_length :]
        if len(image) != image_length:
            raise ValueError("image length")
        raw = header["fingerprint"]
        fingerprint = (
            None
            if raw is None
            else FingerprintResult(
                state=FingerprintResultState(raw["state"]),
                failure_code=(
                    None
                    if raw["failure_code"] is None
                    else FingerprintFailureCode(raw["failure_code"])
                ),
                algorithm_version=raw["algorithm_version"],
                records=tuple(
                    FingerprintRecord(
                        component_index=record["component_index"],
                        instance_count=record["instance_count"],
                        values=unpack_value(record["values"]),
                        instances=tuple(
                            unpack_value(item) for item in record["instances"]
                        ),
                    )
                    for record in raw["records"]
                ),
            )
        )
        reason = header["failure_reason"]
        return ThumbnailResult(
            image=image if header["has_image"] else None,
            geometry=dict(header["geometry"]),
            volume=decode_volume(header["volume"]),
            geometry_outcome=decode_geometry(header["geometry_outcome"]),
            strategy=ThumbnailStrategy(header["strategy"]),
            coverage=decode_coverage(header["coverage"]),
            failure_reason=None if reason is None else ThumbnailFailureReason(reason),
            duration_ms=int(header["duration_ms"]),
            peak_rss_bytes=header["peak_rss_bytes"],
            fingerprint_result=fingerprint,
            phase_stats=decode_phase_stats(header["phase_stats"]),
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        binascii.Error,
        struct.error,
    ) as exc:
        raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED) from exc


class _CallbackWatchdog:
    """Bound native activity while a synchronous publication callback blocks.

    The monitor has no cancellation probe or application/database context. Main
    thread polling/reaping shares the lifecycle lock: the monitor cannot signal
    a process group after its root PID has been reaped and reused. Cancellation
    and publication callbacks remain cooperative on the calling thread.
    """

    def __init__(
        self,
        pid: int,
        deadline: float,
        memory_budget: int,
        lifecycle: WorkerLifecycle = WorkerLifecycle.PROCESS_GROUP,
    ) -> None:
        self.pid: Final[int] = pid
        self.deadline: Final[float] = deadline
        self.memory_budget: Final[int] = memory_budget
        self.worker_lifecycle: Final[WorkerLifecycle] = lifecycle
        self.stopped = Event()
        self.lifecycle = Lock()
        self.failure: WorkerExitCause | None = None
        self.peak_rss: int | None = None
        self.thread = Thread(
            target=self._monitor, name="mesh-output-watchdog", daemon=True
        )

    def _monitor(self) -> None:
        while not self.stopped.is_set():
            # Sampling outside the lifecycle lock lets cleanup withdraw the
            # monitor even if a filesystem read is delayed. Check withdrawal
            # again under the lock before recording a cause or signalling.
            rss = native_process.process_tree_rss_bytes(self.pid)
            with self.lifecycle:
                if self.stopped.is_set():
                    return
                if rss is not None:
                    self.peak_rss = (
                        rss if self.peak_rss is None else max(self.peak_rss, rss)
                    )
                cause = (
                    WorkerExitCause.DEADLINE
                    if time.monotonic() >= self.deadline
                    else WorkerExitCause.MEMORY_LIMIT
                    if rss is not None and rss > self.memory_budget
                    else None
                )
                if cause is not None:
                    self.failure = cause
                    try:
                        if guarded(self.worker_lifecycle):
                            # Leave the sentinel alive to drain escaped descendants.
                            os.kill(self.pid, signal.SIGKILL)
                        else:
                            os.killpg(self.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except OSError:
                        self.failure = WorkerExitCause.SUPERVISION_FAILED
                    return
            self.stopped.wait(_POLL_SECONDS)

    def failure_cause(self) -> WorkerExitCause | None:
        with self.lifecycle:
            return self.failure

    def poll(self, process: worker_launch.Worker) -> int | None:
        with self.lifecycle:
            code = process.poll()
            if code is not None:
                self.stopped.set()
            return code

    def close(self) -> None:
        self.stopped.set()
        # A signal already in progress finishes before the caller reaps/reuses
        # the PID. A late sample observes withdrawal and never signals.
        with self.lifecycle:
            pass
        # Startup may fail before launch or be interrupted immediately after
        # launch. Withdrawal is always safe; joining a never-started thread is not.
        if self.thread.is_alive():
            self.thread.join(timeout=1.0)


def _watchdog_error(cause: WorkerExitCause) -> MeshWorkerError:
    return MeshWorkerError(
        ThumbnailFailureReason.TIMEOUT
        if cause is WorkerExitCause.DEADLINE
        else ThumbnailFailureReason.RESOURCE_LIMIT
        if cause is WorkerExitCause.MEMORY_LIMIT
        else ThumbnailFailureReason.WORKER_FAILED
    )


def _exit_descriptor(pid: int) -> int | None:
    """A descriptor that becomes readable when ``pid`` exits, where there is one.

    Linux only. Without it the supervisor learns of an exit by asking, which
    it then has to do often enough not to add latency to every worker.
    """
    opener = getattr(os, "pidfd_open", None)
    if opener is None:
        return None
    try:
        return opener(pid)
    except OSError:
        return None


def supervise_result(
    command: list[str],
    *,
    memory_budget: int,
    timeout_seconds: float,
    permit: NativePermit | None = None,
    lifecycle: WorkerLifecycle = WorkerLifecycle.PROCESS_GROUP,
    accepted_exit_codes: frozenset[int] = frozenset({0}),
    temporary_directory: Path | None = None,
    environment: dict[str, str] | None = None,
    reply_limit: int = MAX_REPLY_BYTES,
    withdrawn: Callable[[], bool] | None = None,
    on_chunk: Callable[[bytes], None] | None = None,
    on_tick: Callable[[], None] | None = None,
    template_headroom_bytes: int | None = None,
) -> SupervisedReply:
    """Own the process lifecycle and retain observed costs on every exit.

    Tree RSS is sampled, not a kernel high-water mark. None means no sample was
    available. Staged callbacks retain an independent deadline/RSS monitor;
    callbacks themselves and cancellation remain cooperative on this thread.
    ``on_tick`` runs on every supervision pass while the worker lives, under
    that same monitor, so it needs ``on_chunk``.
    No terminal frame can establish the active phase of a killed child.
    """
    if type(reply_limit) is not int or not 0 < reply_limit <= MAX_REPLY_BYTES:
        raise ValueError("invalid worker reply limit")
    if not accepted_exit_codes or any(
        type(code) is not int or not 0 <= code <= 255 or code == RESOURCE_EXIT
        for code in accepted_exit_codes
    ):
        raise ValueError("accepted worker exit codes must be non-resource status codes")
    if on_tick is not None and on_chunk is None:
        raise ValueError("a supervision tick needs staged output")
    started = time.monotonic_ns()
    execution_id = secrets.token_hex(16)
    peak_rss: int | None = None
    reply = bytearray()
    cause = WorkerExitCause.SPAWN_FAILED
    error: MeshWorkerError | None = None
    cancelled: OperationCancelled | None = None
    process: worker_launch.Worker | None = None
    exit_descriptor: int | None = None
    watchdog: _CallbackWatchdog | None = None
    temporary = (
        tempfile.TemporaryDirectory(prefix="printstash-mesh-")
        if temporary_directory is None
        else None
    )
    temporary_path = (
        Path(temporary.name) if temporary is not None else temporary_directory
    )
    assert temporary_path is not None
    if not temporary_path.is_dir():
        raise ValueError("worker temporary directory must exist")
    from app.core.work_priority import current_priority

    inherited = launch_resources(permit) if permit is not None else None
    try:
        try:
            process = worker_launch.launch(
                command,
                environment={
                    **os.environ,
                    **(environment if environment is not None else {}),
                    "OMP_NUM_THREADS": "1",
                    "OPENBLAS_NUM_THREADS": "1",
                    "MKL_NUM_THREADS": "1",
                    "NUMEXPR_NUM_THREADS": "1",
                    "TMPDIR": str(temporary_path),
                    PRIORITY_ENV: current_priority().value,
                    **(inherited.environment if inherited is not None else {}),
                },
                descriptors=inherited.descriptors if inherited is not None else (),
                cwd=Path(application_file).resolve().parent.parent,
                warm=settings.mesh_worker_template_enabled,
                template_headroom_bytes=template_headroom_bytes,
            )
        except OSError as exc:
            raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED) from exc
        cause = WorkerExitCause.SUPERVISION_FAILED
        assert process.stdout is not None
        os.set_blocking(process.stdout.fileno(), False)
        deadline = time.monotonic() + timeout_seconds
        if on_chunk is not None:
            watchdog = _CallbackWatchdog(
                process.pid, deadline, memory_budget, lifecycle
            )
            watchdog.thread.start()
        exit_descriptor = _exit_descriptor(process.pid)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            if exit_descriptor is not None:
                selector.register(exit_descriptor, selectors.EVENT_READ)
            stdout_closed = False
            exit_watched = exit_descriptor is not None
            while True:
                checkpoint()
                if withdrawn is not None and withdrawn():
                    raise OperationCancelled()
                monitored_cause = (
                    watchdog.failure_cause() if watchdog is not None else None
                )
                if monitored_cause is not None:
                    cause = monitored_cause
                    raise _watchdog_error(cause)
                if time.monotonic() >= deadline:
                    cause = WorkerExitCause.DEADLINE
                    raise MeshWorkerError(ThumbnailFailureReason.TIMEOUT)
                # Staged publication already has an independent RSS monitor.
                # Keep a single sampler for that tree, including while callbacks
                # block; duplicate /proc walks only contend with useful work.
                if watchdog is None:
                    rss = native_process.process_tree_rss_bytes(process.pid)
                    if rss is not None:
                        peak_rss = rss if peak_rss is None else max(peak_rss, rss)
                        if rss > memory_budget:
                            cause = WorkerExitCause.MEMORY_LIMIT
                            raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
                # Once the reply has ended only the exit is awaited. Its
                # descriptor wakes this loop the moment it happens; without one
                # the exit has to be asked for, often.
                for key, _ in selector.select(
                    _REAP_POLL_SECONDS
                    if stdout_closed and not exit_watched
                    else _POLL_SECONDS
                ):
                    if key.fd == exit_descriptor:
                        # Readable from now on: stop watching, keep reading
                        # whatever the reply still holds.
                        selector.unregister(key.fd)
                        exit_watched = False
                        continue
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        stdout_closed = True
                        selector.unregister(process.stdout)
                        break
                    reply.extend(chunk)
                    if len(reply) > reply_limit:
                        cause = WorkerExitCause.REPLY_LIMIT
                        raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
                    if on_chunk is not None:
                        on_chunk(chunk)
                        # Fragment arrival is not publication. Keep the paced
                        # cancellation probe here; decoded outputs check fresh
                        # authority immediately before reaching their consumer.
                        checkpoint()
                        if withdrawn is not None and withdrawn():
                            raise OperationCancelled()
                        monitored_cause = (
                            watchdog.failure_cause() if watchdog is not None else None
                        )
                        if monitored_cause is not None:
                            cause = monitored_cause
                            raise _watchdog_error(cause)
                        if time.monotonic() >= deadline:
                            cause = WorkerExitCause.DEADLINE
                            raise MeshWorkerError(ThumbnailFailureReason.TIMEOUT)
                if on_tick is not None:
                    on_tick()
                if stdout_closed:
                    code = (
                        watchdog.poll(process)
                        if watchdog is not None
                        else process.poll()
                    )
                    if code is not None:
                        break
        # EOF only ends the reply: native work may continue after closing stdout.
        # Polling above keeps resource and cancellation checks active until exit.
        if watchdog is not None:
            watchdog.close()
            monitored_cause = watchdog.failure_cause()
            if monitored_cause is not None:
                cause = monitored_cause
                raise _watchdog_error(cause)
        code = process.wait()
        if code in (-signal.SIGKILL, RESOURCE_EXIT):
            # Preserve the existing refusal classification, without claiming
            # that a signal proves an OOM: users and the child can send it too.
            cause = (
                WorkerExitCause.SIGKILL
                if code == -signal.SIGKILL
                else WorkerExitCause.MEMORY_LIMIT
            )
            raise MeshWorkerError(ThumbnailFailureReason.RESOURCE_LIMIT)
        if code not in accepted_exit_codes:
            cause = WorkerExitCause.EXITED_NONZERO
            raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
        checkpoint(force=True)
        if withdrawn is not None and withdrawn():
            raise OperationCancelled()
        cause = (
            WorkerExitCause.EXITED_ZERO if code == 0 else WorkerExitCause.EXITED_NONZERO
        )
    except MeshWorkerError as exc:
        error = exc
        try:
            checkpoint(force=True)
        except OperationCancelled as exc:
            cancelled = exc
            cause = WorkerExitCause.CANCELLED
    except OperationCancelled as exc:
        cancelled = exc
        cause = WorkerExitCause.CANCELLED
    except OSError as exc:
        error = MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
        error.__cause__ = exc
    finally:
        if watchdog is not None:
            watchdog.close()
            monitored_cause = watchdog.failure_cause()
            if (
                monitored_cause is not None
                and cause is WorkerExitCause.SUPERVISION_FAILED
            ):
                # A callback exception remains the exception propagated to its
                # owner; observed native termination still keeps its true cost.
                cause = monitored_cause
            observed_rss = watchdog.peak_rss
            if observed_rss is not None:
                peak_rss = (
                    observed_rss if peak_rss is None else max(peak_rss, observed_rss)
                )
        if exit_descriptor is not None:
            os.close(exit_descriptor)
        try:
            if process is not None:
                terminate_worker(process, lifecycle)
                process.wait()
                reap_descendants(process.pid)
                if process.stdout is not None:
                    process.stdout.close()
        except OSError as exc:
            cause = WorkerExitCause.SUPERVISION_FAILED
            error = MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
            error.__cause__ = exc
        finally:
            try:
                if temporary is not None:
                    temporary.cleanup()
            except OSError as exc:
                cause = WorkerExitCause.SUPERVISION_FAILED
                error = MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
                error.__cause__ = exc
            stats = SupervisionStats(
                execution_id, time.monotonic_ns() - started, peak_rss, len(reply), cause
            )
            if error is not None:
                error.supervision = stats
            from app.modules.media.mesh_observability import record_supervision

            record_supervision(stats)
    if cancelled is not None:
        raise MeshWorkerCancelled(stats) from cancelled
    if error is not None:
        raise error
    assert process is not None and process.returncode is not None
    return SupervisedReply(bytes(reply), stats, process.returncode)


def supervise(
    command: list[str],
    *,
    memory_budget: int,
    timeout_seconds: float,
    lifecycle: WorkerLifecycle = WorkerLifecycle.PROCESS_GROUP,
) -> bytes:
    """Byte-only convenience retained for non-mesh workers and containment probes."""
    return supervise_result(
        command,
        memory_budget=memory_budget,
        timeout_seconds=timeout_seconds,
        lifecycle=lifecycle,
    ).payload


def runtime_overrides() -> dict[str, str | int | float | bool]:
    """The API process's scalar runtime overrides, for the worker to adopt.

    Administrators change some settings at runtime and tests change others; both
    live in an in-process overlay a new process cannot see. Without this the
    worker would apply the environment's defaults to a request the parent
    configured differently. Only scalars cross: every setting the worker reads
    is one.
    """
    from app.core.config import _overlay

    return {
        key: value
        for key, value in dict(_overlay).items()
        if isinstance(value, str | int | float | bool)
    }


ERROR_MAGIC = b"ERR1"


def encode_error(error: GeometryError) -> bytes:
    """The reply a worker sends for a failure that owns a stable code."""
    return ERROR_MAGIC + FingerprintFailureCode(error.code).value.encode("ascii")


def raise_reported_error(payload: bytes) -> None:
    """Raise the failure a worker reported; return if *payload* reports none.

    Only a known closed cause may cross the native worker boundary.
    """
    if not payload.startswith(ERROR_MAGIC):
        return
    try:
        code = FingerprintFailureCode(payload[len(ERROR_MAGIC) :].decode("ascii"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED) from exc
    raise GeometryError(code.value)


def absolute(path: Path) -> str:
    """*path* as the worker must name it.

    Storage may hand back a path relative to this process's working directory;
    the worker starts elsewhere, where a relative path would name nothing.
    """
    return str(path.absolute())


def _prepared_workspace() -> Path | None:
    permit = preparation_runtime.current_permit()
    return preparation_runtime.workspace(permit) if permit is not None else None


def _run_worker(
    module: str,
    spec: dict[str, Any],
    *,
    sources: tuple[MeshSource, ...],
    work: WorkProfile,
    on_chunk: Callable[[bytes], None] | None = None,
    on_tick: Callable[[], None] | None = None,
    deadline: float | None = None,
    amount: Resources | None = None,
    stl_cover: bool = False,
) -> SupervisedReply:
    """Plan a weighted native allowance, then run one supervised worker.

    *amount* overrides the estimate; an admitted caller's permit still wins.
    """
    from app.runtime.compute.client import warm_render

    def check() -> None:
        checkpoint()
        if deadline is not None and time.monotonic() >= deadline:
            raise MeshWorkerError(ThumbnailFailureReason.TIMEOUT)

    from printstash_core.mesh.preview_profile import preview_appearance

    spec = {"preview_appearance": asdict(preview_appearance()), **spec}
    check()
    if isinstance(work, (RasterWork, AnalysisWork)):
        warm_render()
        check()
    existing = current_permit()
    capacity = Resources(native_process.native_capacity().slots, memory_budget_bytes())
    budget = (
        NativeBudget(existing.resources, existing.hard_bytes)
        if existing is not None
        else NativeBudget.full(amount)
        if amount is not None
        else plan_sources(capacity, sources, work=work, stl_cover=stl_cover)
    )
    with (
        admission(
            budget.admission, capacity, checkpoint=check, hard_bytes=budget.hard_bytes
        ) as permit,
        ExitStack() as cleanup,
    ):
        check()
        temporary_directory = None
        if module == "app.modules.media.mesh_worker":
            from app.core.native_settings import capture

            payload = {**spec, "native_settings": capture()}
            if workspace := _prepared_workspace():
                temporary_directory = cleanup.enter_context(
                    worker_output_directory(workspace)
                )
        else:
            payload = {"overrides": runtime_overrides(), **spec}
        command = worker_command(
            module,
            [json.dumps(payload)],
            permit.hard_bytes,
        )
        template_headroom = (
            _THREE_MF_GEOMETRY_TEMPLATE_HEADROOM
            if isinstance(work, GeometryWork)
            and len(sources) == 1
            and sources[0].file_type.lower().lstrip(".") == "3mf"
            and permit.hard_bytes >= MIN_NATIVE_MEMORY
            else None
        )
        return supervise_result(
            command,
            memory_budget=permit.hard_bytes,
            timeout_seconds=(
                float(settings.mesh_worker_timeout_seconds)
                if deadline is None
                else max(0.001, deadline - time.monotonic())
            ),
            permit=permit,
            lifecycle=WorkerLifecycle.GUARDED,
            on_chunk=on_chunk,
            on_tick=on_tick,
            template_headroom_bytes=template_headroom,
            temporary_directory=temporary_directory,
        )


@contextmanager
def worker_output_directory(workspace: Path) -> Iterator[Path]:
    """Own a staged output directory without deleting a replaced name."""
    directory = Path(tempfile.mkdtemp(prefix="printstash-mesh-", dir=workspace))
    owned = directory.lstat()
    identity = (owned.st_dev, owned.st_ino)
    try:
        yield directory
    finally:
        try:
            current = directory.lstat()
        except FileNotFoundError:
            current = None
        if (
            current is not None
            and stat.S_ISDIR(current.st_mode)
            and (current.st_dev, current.st_ino) == identity
        ):
            shutil.rmtree(directory)


@contextmanager
def prepared_worker_result(
    module: str,
    spec: dict[str, Any],
    *,
    workspace: Path,
    sources: tuple[MeshSource, ...],
    work: WorkProfile,
    reply_limit: int = MAX_REPLY_BYTES,
    on_chunk: Callable[[bytes], None] | None = None,
) -> Iterator[tuple[SupervisedReply, Path]]:
    """Supervise native work, then retain staged custody through publication.

    Output bytes and disk capacity are reserved by the caller before this
    workspace is used. Native credits are released after supervised exit and
    descendant cleanup; the caller retains output bytes and disk reservations.
    """
    existing = current_permit()
    capacity = Resources(native_process.native_capacity().slots, memory_budget_bytes())
    budget = (
        NativeBudget(existing.resources, existing.hard_bytes)
        if existing is not None
        else plan_sources(capacity, sources, work=work)
    )
    with worker_output_directory(workspace) as directory:
        owned = directory.lstat()
        identity = (owned.st_dev, owned.st_ino)
        with admission(
            budget.admission,
            capacity,
            checkpoint=checkpoint,
            hard_bytes=budget.hard_bytes,
        ) as permit:
            command = worker_command(
                module,
                [
                    json.dumps(
                        {
                            "overrides": runtime_overrides(),
                            **spec,
                            "output_directory": str(directory),
                        }
                    )
                ],
                permit.hard_bytes,
            )
            reply = supervise_result(
                command,
                memory_budget=permit.hard_bytes,
                timeout_seconds=float(settings.mesh_worker_timeout_seconds),
                permit=permit,
                lifecycle=WorkerLifecycle.GUARDED,
                temporary_directory=directory,
                reply_limit=reply_limit,
                on_chunk=on_chunk,
            )
        try:
            current = directory.lstat()
        except OSError as exc:
            raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED) from exc
        if (
            not stat.S_ISDIR(current.st_mode)
            or (current.st_dev, current.st_ino) != identity
        ):
            raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
        yield reply, directory


def run_worker(
    module: str,
    spec: dict[str, Any],
    *,
    sources: tuple[MeshSource, ...],
    work: WorkProfile,
) -> bytes:
    """Byte reply convenience for STL conversion, embedding and verification."""
    return _run_worker(module, spec, sources=sources, work=work).payload


def read_spec(argv: list[str]) -> dict[str, Any]:
    """The request a worker was started with, after adopting the parent's overrides."""
    (raw,) = argv
    spec = json.loads(raw)
    from app.core.native_settings import installed

    if not installed():
        from app.core.config import _overlay

        _overlay.update(spec["overrides"])
    return spec


def worker_appearance(spec: dict[str, Any]):
    """Scope a render to the appearance supplied by its supervising process."""
    from printstash_core.mesh.preview_profile import (
        DEFAULT_APPEARANCE,
        appearance_scope,
        decode_appearance,
    )

    appearance = (
        decode_appearance(spec["preview_appearance"])
        if "preview_appearance" in spec
        else DEFAULT_APPEARANCE
    )
    return appearance_scope(appearance)


def _work_profile(request: ThumbnailRequest) -> WorkProfile:
    raster: RasterWork | None = None
    if request.views is not None:
        from app.modules.media.preview_contracts import height_for

        # Views are encoded one at a time: one live raster, like the batch.
        width = request.views.width
        raster = RasterWork(width, height_for(width), 1, RasterCodec.WEBP)
    elif request.include_thumbnail:
        width = int(request.width or settings.model_thumbnail_width)
        height = int(request.height or round(width * 3 / 4))
        raster = RasterWork(
            width, height, 1, RasterCodec(request.output_format.lower())
        )
    return (
        AnalysisWork(raster)
        if request.include_fingerprint
        else raster
        if raster is not None
        else GeometryWork()
    )


# A first attempt under an optimistic claim ends with one of these when its
# allowance was too small: a refusal, or OCCT failing its allocations.
_ESCALATED_FAILURES = frozenset(
    {ThumbnailFailureReason.RESOURCE_LIMIT, ThumbnailFailureReason.WORKER_FAILED}
)


def _source_size(path: Path) -> int | None:
    """The source's size, or ``None`` when it cannot be read (the worker reports why)."""
    try:
        return path.stat().st_size
    except OSError:
        return None


def _refused_for_memory(result: ThumbnailResult) -> bool:
    return result.failure_reason is ThumbnailFailureReason.RESOURCE_LIMIT or (
        isinstance(result.geometry_outcome, GeometryRefused)
        and result.geometry_outcome.reason is ThumbnailFailureReason.RESOURCE_LIMIT
    )


def generate(
    request: ThumbnailRequest,
    *,
    on_output: OutputSink | None = None,
    handoff: ThumbnailHandoff | None = None,
) -> ThumbnailResult:
    """`ThumbnailEngine.generate` for *request*, run in a supervised child.

    A STEP part's tessellation density is unknown until it runs, so it is first
    admitted under an optimistic claim. Its outputs are held until that attempt
    succeeds; a memory refusal or an allocation crash discards them and runs the
    derivative once more under the whole pool, so nothing is published twice.
    """
    optimistic = (
        optimistic_step_claim(
            Resources(1, memory_budget_bytes()),
            _work_profile(request),
            source_bytes=_source_size(request.path),
        )
        if current_permit() is None
        and mesh_policy.canonical_suffix(request.path, request.file_type)
        in (".step", ".stp")
        else None
    )
    if optimistic is None:
        return _generate_once(request, on_output=on_output, handoff=handoff)
    held: list[BasicOutput] = []
    try:
        result = _generate_once(
            request, on_output=held.append, handoff=handoff, amount=optimistic
        )
    except MeshWorkerError as exc:
        if exc.reason not in _ESCALATED_FAILURES:
            raise
        reason: ThumbnailFailureReason = exc.reason
    else:
        if not _refused_for_memory(result):
            for output in held:
                if on_output is not None:
                    checkpoint(force=True)
                    on_output(output)
            return result
        reason = ThumbnailFailureReason.RESOURCE_LIMIT
    from app.modules.media.mesh_observability import record_escalation

    record_escalation(request.path.suffix.lower().lstrip("."), optimistic, reason)
    return _generate_once(
        request,
        on_output=on_output,
        handoff=handoff,
        amount=Resources(1, memory_budget_bytes()),
    )


class _StreamKind(Enum):
    GEOMETRY = "geometry"
    THUMBNAIL = "thumbnail"
    VIEWS = "views"
    # Fingerprint analysis or a prepared handoff: work after the last output.
    LATER_WORK = "later_work"


def _stream_kind(output: BasicOutput) -> _StreamKind:
    if isinstance(output, GeometryOutput):
        return _StreamKind.GEOMETRY
    if isinstance(output, ThumbnailOutput):
        return _StreamKind.THUMBNAIL
    if isinstance(output, ViewsReady | ViewsRefused):
        return _StreamKind.VIEWS
    raise TypeError("unknown_mesh_basic_output")


def _streamed_outputs(request: ThumbnailRequest, *, prepared: bool) -> set[_StreamKind]:
    """What a worker for *request* still owes before it has nothing left to do."""
    return {
        kind
        for kind, wanted in (
            (_StreamKind.GEOMETRY, request.include_geometry),
            (_StreamKind.THUMBNAIL, request.include_thumbnail),
            (_StreamKind.VIEWS, request.views is not None),
            (_StreamKind.LATER_WORK, request.include_fingerprint or prepared),
        )
        if wanted
    }


def _generate_once(
    request: ThumbnailRequest,
    *,
    on_output: OutputSink | None,
    handoff: ThumbnailHandoff | None,
    amount: Resources | None = None,
) -> ThumbnailResult:
    decoder = FrameDecoder(request, prepared=handoff is not None)
    geometry_output: GeometryOutput | None = None
    thumbnail_output: ThumbnailOutput | None = None
    prepared_output: PreparedThumbnailOutput | None = None
    fallback_stats: SupervisionStats | None = None
    awaited = _streamed_outputs(request, prepared=handoff is not None)
    held: list[BasicOutput] = []
    held_since = 0.0

    def deliver(output: BasicOutput) -> None:
        if on_output is not None:
            checkpoint(force=True)
            on_output(output)

    def release_held() -> None:
        while held:
            deliver(held.pop(0))

    def tick() -> None:
        # A worker still alive this long after its last output is doing
        # something else: publish now, as on arrival, so the output survives
        # a later deadline or cancellation.
        if held and time.monotonic() - held_since >= _HOLD_LAST_OUTPUT_SECONDS:
            release_held()

    def receive(chunk: bytes) -> None:
        nonlocal geometry_output, thumbnail_output, prepared_output, held_since
        outputs = iter(decoder.feed(chunk))
        while True:
            try:
                output = next(outputs)
            except StopIteration:
                break
            except MeshProtocolError as exc:
                raise MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED) from exc
            if isinstance(output, GeometryOutput):
                geometry_output = output
            elif isinstance(output, ThumbnailOutput):
                thumbnail_output = output
            elif isinstance(output, PreparedThumbnailOutput):
                prepared_output = output
                continue
            elif not isinstance(output, ViewsReady | ViewsRefused):
                continue
            awaited.discard(_stream_kind(output))
            if awaited:
                # The worker is still producing: publishing now overlaps its work.
                deliver(output)
            else:
                # Nothing is left for the worker but its final frame and exit.
                # Publishing waits for the native permit to be released, so
                # the next worker is not held behind this Job's database writes.
                held.append(output)
                held_since = time.monotonic()

    spec = {
        "path": absolute(request.path),
        "file_type": request.file_type,
        "width": request.width,
        "height": request.height,
        "include_geometry": request.include_geometry,
        "include_thumbnail": request.include_thumbnail,
        "check_embedded_3mf_preview": request.check_embedded_3mf_preview,
        "include_fingerprint": request.include_fingerprint,
        "triangle_cap": request.triangle_cap,
        "output_format": request.output_format,
        "reason": request.reason,
        "views": None
        if request.views is None
        else {
            "recipe": request.views.recipe,
            "include_poles": request.views.include_poles,
            "source_sha256": request.views.source_sha256,
            "width": request.views.width,
            "planar_cover": request.views.planar_cover,
        },
    }
    work = _work_profile(request)
    with ExitStack() as resources:
        directory: Path | None = None
        directory_identity: tuple[int, int] | None = None
        if handoff is not None:
            directory = resources.enter_context(
                worker_output_directory(handoff.workspace)
            )
            owned = directory.stat()
            directory_identity = (owned.st_dev, owned.st_ino)
            spec["prepare_directory"] = str(directory)
            spec["prepare_deadline"] = handoff.deadline
        if request.include_fingerprint and mesh_policy.canonical_suffix(
            request.path, request.file_type
        ) in (".step", ".stp"):
            from printstash_core.mesh.similarity.budgets import MAX_ANALYSIS_FACES

            from app.db.session import get_session_factory
            from app.modules.storage.capacity import CapacityManager, CapacityResource

            faces = min(settings.mesh_max_render_triangles, MAX_ANALYSIS_FACES)
            reservation = CapacityManager(get_session_factory()).reserve(
                "step-tessellation:" + secrets.token_hex(12),
                [
                    CapacityResource.for_path(
                        _prepared_workspace() or Path(tempfile.gettempdir()),
                        max(faces, 1) * 96 + 1024 * 1024 + 64 * 1024,
                        role="STEP tessellation",
                    )
                ],
                transient=True,
            )
            resources.callback(reservation.release)
        run_options = {"deadline": handoff.deadline} if handoff is not None else {}
        try:
            reply = _run_worker(
                "app.modules.media.mesh_worker",
                spec,
                sources=(
                    MeshSource(request.path, request.file_type or request.path.suffix),
                ),
                work=work,
                on_chunk=receive,
                on_tick=tick,
                amount=amount,
                stl_cover=(
                    request.include_thumbnail
                    and request.views is None
                    and not request.include_fingerprint
                    and handoff is None
                ),
                **run_options,
            )
        except MeshWorkerError:
            # An output that arrived before the failure is published, as it
            # would have been had it been delivered on arrival.
            release_held()
            raise
        release_held()
        try:
            final = decoder.finish()
            if prepared_output is not None:
                assert (
                    handoff is not None
                    and directory is not None
                    and directory_identity is not None
                )
                packet = prepared_output.packet

                def recover() -> bytes:
                    nonlocal fallback_stats
                    assert (
                        handoff is not None
                        and directory is not None
                        and directory_identity is not None
                    )
                    recovered = _render_packet_cpu(
                        packet, directory, directory_identity, handoff
                    )
                    fallback_stats = recovered.stats
                    return recovered.payload

                image = handoff.complete(
                    packet,
                    directory,
                    directory_identity,
                    fallback=recover,
                )
                peaks = [
                    value
                    for value in (
                        final.peak_rss_bytes,
                        reply.stats.peak_tree_rss_bytes,
                        fallback_stats.peak_tree_rss_bytes
                        if fallback_stats is not None
                        else None,
                    )
                    if value is not None
                ]
                peak_rss = max(peaks, default=None)
                from app.core.logging import get_logger

                get_logger(__name__).info(
                    "thumbnail_handoff_supervision %s",
                    json.dumps(
                        {
                            "event": "thumbnail_handoff_supervision",
                            "handoff_id": handoff.identity,
                            "parser_execution_id": reply.stats.execution_id,
                            "fallback_execution_id": fallback_stats.execution_id
                            if fallback_stats is not None
                            else None,
                            "peak_supervised_rss_bytes": peak_rss,
                        }
                    ),
                )
                coverage = replace(
                    prepared_output.coverage, preview=PreviewCoverage.COMPLETE
                )
                thumbnail_output = ThumbnailOutput(
                    image,
                    ThumbnailStrategy.FULL,
                    coverage,
                    None,
                    max(
                        round(
                            (
                                time.monotonic()
                                - handoff.deadline
                                + settings.mesh_worker_timeout_seconds
                            )
                            * 1000
                        ),
                        0,
                    ),
                    peak_rss,
                )
                final = replace(
                    final,
                    coverage=replace(final.coverage, preview=PreviewCoverage.COMPLETE),
                    duration_ms=thumbnail_output.duration_ms,
                    peak_rss_bytes=peak_rss,
                )
                if on_output is not None:
                    checkpoint(force=True)
                    on_output(thumbnail_output)
            if geometry_output is None:
                from printstash_core.mesh.measurements import (
                    VolumeNotCalculated,
                    VolumeNotCalculatedCause,
                )

                geometry = MeshMeasurements.unavailable().geometry
                volume = VolumeNotCalculated(VolumeNotCalculatedCause.NOT_REQUESTED)
                outcome = GeometryNotRequested()
            else:
                geometry = geometry_output.geometry
                volume = geometry_output.volume
                outcome = geometry_output.outcome
            result = ThumbnailResult(
                image=thumbnail_output.image if thumbnail_output is not None else None,
                geometry=geometry,
                geometry_outcome=outcome,
                volume=volume,
                strategy=thumbnail_output.strategy
                if thumbnail_output is not None
                else ThumbnailStrategy.NONE,
                coverage=final.coverage,
                failure_reason=thumbnail_output.failure_reason
                if thumbnail_output is not None
                else None,
                duration_ms=final.duration_ms,
                peak_rss_bytes=final.peak_rss_bytes,
                fingerprint_result=final.fingerprint,
                phase_stats=final.phase_stats,
                supervision=reply.stats,
                fallback_supervision=fallback_stats,
            )
        except TimeoutError as exc:
            error = MeshWorkerError(ThumbnailFailureReason.TIMEOUT)
            error.supervision = reply.stats
            raise error from exc
        except MeshWorkerError as exc:
            if exc.supervision is None:
                exc.supervision = reply.stats
            raise
        except (ValueError, TypeError, AttributeError, OSError) as exc:
            error = MeshWorkerError(ThumbnailFailureReason.WORKER_FAILED)
            error.supervision = reply.stats
            raise error from exc
        from app.modules.media.mesh_observability import record_phases

        record_phases(result.phase_stats, reply.stats)
        return result


def _render_packet_cpu(
    packet: PacketDescriptor,
    directory: Path,
    directory_identity: tuple[int, int],
    handoff: ThumbnailHandoff,
) -> SupervisedReply:
    """Recover one valid GPU refusal under the original deadline, without parsing."""
    from app.modules.media.native_budget import request as request_resources

    handoff.check(force=True)
    capacity = native_process.native_capacity()
    amount = request_resources(
        capacity,
        (packet.face_count,),
        work=RasterWork(handoff.plan.width, handoff.plan.height, 1, RasterCodec.WEBP),
    )
    with admission(amount, capacity, checkpoint=handoff.check) as permit:
        handoff.check(force=True)
        from printstash_core.mesh.preview_profile import preview_appearance

        spec = {
            "preview_appearance": asdict(preview_appearance()),
            "overrides": {**runtime_overrides(), "compute_mode": "cpu"},
            "directory": str(directory),
            "directory_identity": directory_identity,
            "packet": asdict(packet),
            "width": handoff.plan.width,
            "height": handoff.plan.height,
        }
        reply = supervise_result(
            worker_command(
                "app.modules.media.thumbnail_cpu_worker",
                [json.dumps(spec)],
                permit.hard_bytes,
            ),
            memory_budget=permit.hard_bytes,
            timeout_seconds=max(0.001, handoff.deadline - time.monotonic()),
            permit=permit,
            lifecycle=WorkerLifecycle.GUARDED,
        )
        handoff.check(force=True)
        if not reply.payload:
            raise MeshWorkerError(ThumbnailFailureReason.RENDERER_NO_OUTPUT)
        return reply
