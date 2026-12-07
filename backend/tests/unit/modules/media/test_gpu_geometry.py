"""Indexed GPU preparation retains its buffer leases until a completion fence.

The native API fake records uploads and lifetime, not shader execution. Physical
shader correctness is checked by the startup canary and optional GPU diagnostic.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest
from printstash_core.mesh.render_geometry import PreparedRender

from app.modules.media.gpu_geometry import CompletionFence
from app.runtime.compute.budget import Residency


class Buffer:
    def __init__(self, size, queue):
        self.queue = queue
        self.data = bytearray(size)
        self.destroyed = False

    def destroy(self):
        self.destroyed = True

    def map_sync(self, mode):
        assert not self.destroyed
        self.queue.fences += 1

    def unmap(self):
        assert not self.destroyed


class Queue:
    def __init__(self):
        self.submissions = 0
        self.fences = 0
        self.fail_submit = False

    def write_buffer(self, buffer, offset, data):
        incoming = memoryview(data).cast("B")
        assert not buffer.destroyed
        assert offset + len(incoming) <= len(buffer.data)
        buffer.data[offset : offset + len(incoming)] = incoming

    def submit(self, commands):
        self.submissions += len(commands)
        if self.fail_submit:
            raise RuntimeError("injected native submission failure")

    def on_submitted_work_done_sync(self):
        raise AssertionError("native callback completion is not portable")

    def read_buffer(self, buffer):
        self.fences += 1
        return memoryview(buffer.data)


class Pipeline:
    def get_bind_group_layout(self, index):
        return index


class ComputePass:
    def set_pipeline(self, pipeline):
        self.pipeline = pipeline

    def set_bind_group(self, index, group):
        self.group = group

    def dispatch_workgroups(self, *counts):
        self.count = counts

    def end(self):
        return None


class Encoder:
    def clear_buffer(self, buffer):
        assert not buffer.destroyed
        buffer.data[:] = bytes(len(buffer.data))

    def begin_compute_pass(self):
        return ComputePass()

    def finish(self):
        return self


class Device:
    def __init__(self):
        self.limits = {
            "max-storage-buffer-binding-size": 1024**2,
            "max-compute-workgroups-per-dimension": 65535,
        }
        self.queue = Queue()
        self.buffers = []
        self.fail_buffer_number = None

    def create_shader_module(self, *, code):
        return code

    def create_compute_pipeline(self, **kwargs):
        return Pipeline()

    def create_render_pipeline(self, **kwargs):
        return Pipeline()

    def create_buffer(self, *, size, usage):
        if len(self.buffers) == self.fail_buffer_number:
            raise MemoryError("injected native allocation failure")
        buffer = Buffer(size, self.queue)
        self.buffers.append(buffer)
        return buffer

    def create_bind_group(self, **kwargs):
        return kwargs

    def create_command_encoder(self):
        return Encoder()


@pytest.fixture
def device(monkeypatch):
    # GPU dependencies remain optional in the ordinary CPU test installation.
    # This fake owns only the native boundary; no shader math is emulated.
    monkeypatch.setitem(
        sys.modules,
        "wgpu",
        SimpleNamespace(
            BufferUsage=SimpleNamespace(
                STORAGE=128, COPY_DST=8, COPY_SRC=4, MAP_READ=1
            ),
            MapMode=SimpleNamespace(READ=1),
        ),
    )
    return Device()


@pytest.fixture
def prepared():
    faces = np.asarray([[0, 1, 2], [0, 0, 0]], dtype=np.int64)
    return PreparedRender(
        np.asarray([[0, 0, 0], [10, 0, 0], [0, 10, 0]], dtype=np.float32),
        2,
        lambda size: iter([faces]),
        np.arange(3, dtype=np.int64),
        np.array([[[0, 0, 1]] * 3, [[0, 0, 0]] * 3], dtype=np.float32),
    )


class TestCompletionFence:
    def test_ledger_release_invalidates_the_native_buffer(self, device):
        memory = Residency(64)
        fence = CompletionFence(device, memory)
        buffer = fence.buffer
        memory.unpin(fence.key)
        memory.remove(fence.key)

        assert fence.closed
        assert fence.buffer is None
        assert buffer.destroyed
        fence.close()
        with pytest.raises(RuntimeError, match="compute_geometry_fence_closed"):
            fence.wait()
        assert memory.used == 0


class TestRendererUpload:
    def test_small_models_share_the_compact_path(self, device, prepared):
        from app.modules.media.webgpu_render import Renderer

        memory = Residency(1024**2)
        renderer = Renderer(device, memory, packing_min_faces=3)
        result = renderer.upload(prepared, "geometry:small")

        assert len(result.positions.data) == 36
        assert len(result.faces.data) == 24
        assert renderer.gpu_geometry_uploads == 1
        assert renderer.cpu_geometry_uploads == 0
        assert renderer.packer is not None
        assert memory.entries["geometry:small"].size == 164
        renderer.close()
        assert memory.used == 0

    def test_reuses_the_same_compact_allocation(self, device, prepared):
        from app.modules.media.webgpu_render import Renderer

        memory = Residency(1024**2)
        renderer = Renderer(device, memory)
        first = renderer.upload(prepared, "geometry:one")
        second = renderer.upload(prepared, "geometry:one")

        assert first is second
        assert renderer.uploads == renderer.cache_hits == 1
        assert len(renderer.packer.pending) == 1
        renderer.close()
        assert memory.used == 0

    def test_reopens_owner_after_renderer_workspace_eviction(self, device, prepared):
        from app.modules.media.webgpu_render import Renderer

        memory = Residency(1024**2)
        renderer = Renderer(device, memory)
        renderer.upload(prepared, "geometry:first")
        first = renderer.packer
        assert first is not None

        renderer.close()
        assert first.fence.closed
        assert renderer.packer is None
        renderer.upload(prepared, "geometry:second")

        assert renderer.gpu_geometry_uploads == 2
        assert renderer.packer is not None
        assert renderer.packer is not first
        assert not renderer.packer.fence.closed
        renderer.close()
        assert memory.used == 0
        assert device.queue.fences == 2
