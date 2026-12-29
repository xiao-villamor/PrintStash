# pyright: basic
"""A webcam for the emulated Moonraker printer, drawn from the G-code on its bed.

``GET /`` is a page to watch and control it. The camera is ``/snapshot.jpg`` and
``/stream.mjpeg``, and ``/server/webcams/list`` advertises both. For tests:

- ``PUT /gcode?name=`` loads the request's body on the printer; ``&start=true`` prints it.
- ``GET /state`` tells what the camera sees. ``POST /control`` changes any of ``Control``.

These paths need no Moonraker API key, as with a webcam of its own beside the printer.
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
from collections.abc import AsyncIterator
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field

from .camera_scene import Failure, Pose, Renderer, Shot
from .gcode_path import Toolpath, demo_gcode, read_toolpath
from .mock_printer import MockState

DEMO = "demo-vase.gcode"
PAGE = Path(__file__).with_name("mock_camera.html")
FRAMES_PER_SECOND = 5
SLOW_SECONDS = 30


class Fault(StrEnum):
    NONE = "none"
    SPAGHETTI = "spaghetti"
    DETACHED = "detached"
    DARK = "dark"
    OFFLINE = "offline"
    SLOW = "slow"
    GARBAGE = "garbage"


class Control(BaseModel):
    """What the page and a test may change. ``fault_at`` starts a failure in the past."""

    model_config = ConfigDict(extra="forbid")

    start: str | None = None
    progress: float | None = Field(None, ge=0, le=1)
    playing: bool | None = None
    duration: float | None = Field(None, ge=1)
    azimuth: float | None = Field(None, allow_inf_nan=False)
    elevation: float | None = Field(None, ge=4, le=80)
    zoom: float | None = Field(None, ge=0.4, le=4)
    color: str | None = Field(None, pattern="^#[0-9a-fA-F]{6}$")
    fault: Fault | None = None
    fault_at: float | None = Field(None, ge=0, le=1)


class Camera:
    def __init__(self, printer: MockState, width: int, height: int) -> None:
        self.printer = printer
        self.pose = Pose()
        self.color = "#e8792b"
        self.fault = Fault.NONE
        self.fault_at = 0.0
        self._renderer = Renderer(width, height)
        self._noise = np.random.default_rng(3).normal(0, 2.6, (height, width, 1))
        self._font = ImageFont.load_default(size=15)
        self._lock = threading.Lock()
        self._read: tuple[bytes, Toolpath] = (b"", Toolpath())
        self._last: tuple[tuple[object, ...], float, bytes] = ((), 0.0, b"")

    def progress(self) -> float:
        self.printer.status()
        return self.printer.sim.progress()

    def start(self, name: str) -> None:
        if name not in self.printer.file_contents:
            raise HTTPException(404, "This file is not on the printer")
        if self.printer.sim.is_active():
            self.printer.cancel()
        self.fault = Fault.NONE
        self.printer.start(name)

    def change(self, wanted: Control) -> None:
        sim = self.printer.sim
        if wanted.start is not None:
            self.start(wanted.start)
        if wanted.duration is not None:
            sim.pace(wanted.duration)
        if wanted.playing is not None:
            (sim.resume if wanted.playing else sim.pause)()
        if wanted.progress is not None:
            if not sim.is_active():
                raise HTTPException(409, "Nothing is printing")
            sim.seek(wanted.progress)
        self.pose = Pose(
            self.pose.azimuth if wanted.azimuth is None else wanted.azimuth,
            self.pose.elevation if wanted.elevation is None else wanted.elevation,
            self.pose.zoom if wanted.zoom is None else wanted.zoom,
        )
        self.color = wanted.color or self.color
        if wanted.fault is not None:
            self.fault, self.fault_at = wanted.fault, self.progress()
        if wanted.fault_at is not None:
            self.fault_at = wanted.fault_at
        with self._lock:
            self._last = ((), 0.0, b"")

    def toolpath(self) -> Toolpath:
        """The path of what is on the bed, read once for each print."""
        content = self.printer.on_bed if self.printer.sim.filename else b""
        with self._lock:
            if self._read[0] is not content:
                self._read = (content, read_toolpath(content))
            return self._read[1]

    async def describe(self) -> dict[str, Any]:
        stats, done = self.printer.status()["print_stats"], self.progress()
        tool = await asyncio.to_thread(self.toolpath)
        laid = tool.laid(done)
        return {
            "file": stats["filename"],
            "printer": stats["state"],
            "files": sorted(self.printer.file_contents),
            "progress": done,
            "playing": stats["state"] == "printing",
            "duration": self.printer.sim.total_seconds / self.printer.sim.speed,
            "segments": len(tool.clock),
            "layer_z": float(tool.end[laid - 1][2]) if laid else 0.0,
            "azimuth": self.pose.azimuth,
            "elevation": self.pose.elevation,
            "zoom": self.pose.zoom,
            "color": self.color,
            "fault": self.fault,
            "fault_at": self.fault_at,
        }

    async def picture(self) -> bytes:
        if self.fault is Fault.GARBAGE:
            return b"this is not a picture"
        done, active = self.progress(), self.printer.sim.is_active()
        return await asyncio.to_thread(self._paint, done, active)

    def _paint(self, done: float, active: bool) -> bytes:
        tool = self.toolpath()
        fails = self.fault in tuple(Failure)
        shot = Shot(
            tool=tool,
            laid=tool.laid(done),
            printing=active,
            pose=self.pose,
            color=_rgb(self.color),
            failure=Failure(self.fault) if fails else None,
            failed_after=tool.laid(self.fault_at) if fails else 0,
        )
        view = (id(tool), shot.pose, shot.color, self.fault, self.fault_at)
        with self._lock:
            seen, at, jpeg = self._last
            if seen == view and time.monotonic() - at < 0.9 / FRAMES_PER_SECOND:
                return jpeg
            jpeg = self._develop(self._renderer.frame(shot), done)
            self._last = (view, time.monotonic(), jpeg)
            return jpeg

    def _develop(self, image: Image.Image, done: float) -> bytes:
        """Add sensor noise and the label that tells this from a real camera."""
        shift = time.monotonic_ns() // 1_000_000 % self._noise.shape[0]
        pixels = np.asarray(image, float) + np.roll(self._noise, shift, axis=0)
        if self.fault is Fault.DARK:
            pixels *= 0.06
        image = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8))
        draw = ImageDraw.Draw(image)
        label = f"SIMULATED  {datetime.now():%Y-%m-%d %H:%M:%S}  {done:.0%}"
        for offset, ink in ((1, (0, 0, 0)), (0, (235, 235, 235))):
            draw.text((12 + offset, 10 + offset), label, font=self._font, fill=ink)
        out = io.BytesIO()
        image.save(out, "JPEG", quality=82)
        return out.getvalue()


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def add_camera(
    app: FastAPI, printer: MockState, size: tuple[int, int] = (1280, 720)
) -> Camera:
    """Point a webcam at the bed of an emulated printer."""
    camera = Camera(printer, *size)
    printer.store(DEMO, demo_gcode())
    printer.webcams.append(
        {
            "uid": "emulated-camera",
            "name": "Emulated camera",
            "enabled": True,
            "service": "mjpegstreamer",
            "snapshot_url": "snapshot.jpg",
            "stream_url": "stream.mjpeg",
        }
    )
    printer.without_key |= {
        "/",
        "/control",
        "/gcode",
        "/snapshot.jpg",
        "/state",
        "/stream.mjpeg",
    }

    def refuse_offline() -> None:
        if camera.fault is Fault.OFFLINE:
            raise HTTPException(503, "Camera offline")

    @app.get("/", response_class=HTMLResponse)
    async def page() -> str:
        return PAGE.read_text(encoding="utf-8")

    @app.get("/state")
    async def state() -> dict[str, Any]:
        return await camera.describe()

    @app.post("/control")
    async def control(wanted: Control) -> dict[str, Any]:
        camera.change(wanted)
        return await camera.describe()

    @app.put("/gcode")
    async def load(name: str, request: Request, start: bool = False) -> dict[str, Any]:
        content = await request.body()
        if not len((await asyncio.to_thread(read_toolpath, content)).clock):
            raise HTTPException(
                422, "This file is not text G-code that extrudes filament"
            )
        printer.store(name, content)
        if start:
            camera.start(name)
        return await camera.describe()

    @app.get("/snapshot.jpg")
    async def snapshot() -> Response:
        refuse_offline()
        if camera.fault is Fault.SLOW:
            await asyncio.sleep(SLOW_SECONDS)
        return Response(
            await camera.picture(),
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    async def frames() -> AsyncIterator[bytes]:
        while camera.fault is not Fault.OFFLINE:
            jpeg = await camera.picture()
            head = f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n"
            yield head.encode() + jpeg + b"\r\n"
            slow = camera.fault is Fault.SLOW
            await asyncio.sleep(SLOW_SECONDS if slow else 1 / FRAMES_PER_SECOND)

    @app.get("/stream.mjpeg")
    async def stream() -> StreamingResponse:
        refuse_offline()
        return StreamingResponse(
            frames(), media_type="multipart/x-mixed-replace; boundary=frame"
        )

    return camera
