"""Transient GPU buffer ownership shared by the compact geometry path.

A completion fence keeps a buffer lease alive until the device signals the
submitted work done; the residency ledger can still invalidate it.
"""

from __future__ import annotations

import time
from typing import Any

from app.runtime.compute.budget import Residency

FACE_CHUNK = 64_000
# Completed warm upload/render measurements on indexed meshes and STL soup
# crossed 1.5x at ~20k faces; small inputs keep canonical CPU packing. Adapter
# qualification still controls render admission and validates the startup canary.
GPU_PACK_MIN_FACES: int | None = 20_000


class CompletionFence:
    """Preallocated queue completion without a callback or allocation on failure."""

    def __init__(self, device: Any, memory: Residency):
        import wgpu

        self.device = device
        self.memory = memory
        self.key = f"packing-fence:{id(self)}"
        self.buffer = None
        self.closed = False

        def release() -> None:
            if self.buffer is not None:
                self.buffer.destroy()
                self.buffer = None
            self.closed = True

        memory.reserve(self.key, 4, release, time.monotonic())
        memory.pin(self.key, time.monotonic())
        try:
            self.buffer = device.create_buffer(
                size=4, usage=wgpu.BufferUsage.MAP_READ | wgpu.BufferUsage.COPY_DST
            )
        except BaseException:
            self.close()
            raise

    def wait(self) -> None:
        import wgpu

        if self.closed:
            raise RuntimeError("compute_geometry_fence_closed")
        assert self.buffer is not None
        encoder = self.device.create_command_encoder()
        encoder.clear_buffer(self.buffer)
        self.device.queue.submit([encoder.finish()])
        self.buffer.map_sync(wgpu.MapMode.READ)
        self.buffer.unmap()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.memory.unpin(self.key)
            self.memory.remove(self.key)


