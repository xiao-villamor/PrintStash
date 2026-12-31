"""Only complete GPU workspaces can be reused for a resolution or encoded."""

import sys

import numpy as np
import pytest

from app.modules.media.gpu_postprocess import (
    Postprocessor,
    coefficients,
    workspace_bytes,
)
from tests.fakes.gpu_device import API, Buffer, Device, Texture


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setitem(sys.modules, "wgpu", API)
    monkeypatch.setattr(API.TextureUsage, "COPY_DST", 2, raising=False)
    processor = Postprocessor(Device())
    try:
        yield processor
    finally:
        processor.close()


class TestCoefficients:
    @pytest.mark.parametrize("size", [1, 17, 640, 1280])
    def test_preserves_identity_sampling(self, size):
        kernel = coefficients(size, 1)
        np.testing.assert_array_equal(kernel[:, 0], np.arange(size))
        assert (kernel[:, 1] == 1).all()
        assert (kernel[:, 2] == 2**22).all()
        assert (kernel[:, 3:] == 0).all()

    @pytest.mark.parametrize("size", [1, 17, 640, 1280])
    def test_bounds_lanczos_support(self, size):
        kernel = coefficients(size, 2)
        assert (kernel[:, 0] >= 0).all()
        assert (kernel[:, 0] + kernel[:, 1] <= size * 2).all()
        assert (kernel[:, 1] <= 13).all()
        np.testing.assert_allclose(kernel[:, 2:].sum(axis=1), 2**22, atol=6, rtol=0)

    @pytest.mark.parametrize("size,factor", [(0, 2), (1281, 2), (64, 3)])
    def test_refuses_unsupported_dimensions(self, size, factor):
        with pytest.raises(ValueError, match="compute_postprocess_dimensions"):
            coefficients(size, factor)

    def test_accounts_for_postprocess_buffers(self):
        assert workspace_bytes(640, 480, 2) == 640 * 480 * 16 + 1120 * 60 + 16


class TestPostprocessor:
    @pytest.mark.parametrize("allocated", range(6))
    def test_releases_partial_workspace(self, owner, allocated):
        device = owner.device
        device.fail_allocation = allocated
        with pytest.raises(MemoryError, match="injected allocation failure"):
            owner.prepare(17, 13, 2)

        assert owner.size is None
        assert len(device.buffers) == allocated
        assert all(buffer.destroyed for buffer in device.buffers)
        assert not owner.buffers

    def test_retries_failed_filter_upload(self, owner):
        device = owner.device
        device.fail_allocation = 2
        with pytest.raises(MemoryError, match="injected allocation failure"):
            owner.prepare(17, 13, 2)
        device.fail_allocation = None

        owner.prepare(17, 13, 2)

        assert owner.size == (17, 13, 2)
        fresh = device.buffers[2:]
        assert len(fresh) == 6
        assert all(not buffer.destroyed for buffer in fresh)
        assert owner.uniform.data == np.asarray([17, 13, 26, 2], dtype="<u4").tobytes()
        owner.encode(
            device.create_command_encoder(), Texture(), Buffer(17 * 13 * 4, device), 0
        )
        assert device.dispatches == [(3, 4), (3, 2)]
        assert {
            entry["resource"]["buffer"]
            for group in device.groups
            for entry in group["entries"]
            if entry["binding"] != 0
        } == set(fresh)

    def test_reuses_ready_workspace(self, owner):
        owner.prepare(17, 13, 2)
        original = owner.device.buffers.copy()

        owner.prepare(17, 13, 2)

        assert owner.device.buffers == original
        assert all(not buffer.destroyed for buffer in original)

    @pytest.mark.parametrize("failed_resize", [False, True])
    def test_refuses_encoding_released_workspace(self, owner, failed_resize):
        device = owner.device
        owner.prepare(8, 8, 1)
        if failed_resize:
            device.fail_allocation = len(device.buffers) + 2
            with pytest.raises(MemoryError):
                owner.prepare(17, 13, 2)
        else:
            owner.close()

        with pytest.raises(RuntimeError, match="compute_postprocess_unprepared"):
            owner.encode(
                device.create_command_encoder(), Texture(), Buffer(256, device), 0
            )
        assert not device.groups
        assert all(buffer.destroyed for buffer in device.buffers)

    def test_uploads_the_canonical_vignette_in_pixel_order(self, owner):
        width, height = 37, 23
        x, y = np.meshgrid(
            np.linspace(-1, 1, width, dtype=np.float32),
            np.linspace(-1, 1, height, dtype=np.float32),
        )
        expected = 1.0 - 0.18 * np.clip(x**2 + y**2, 0, 1)
        owner.prepare(width, height, 2)
        assert owner.vignette.data == expected.tobytes()


class TestNativeCanary:
    def test_releases_texture_on_readback_allocation_failure(self, owner, monkeypatch):
        device = owner.device
        texture = Texture()
        monkeypatch.setattr(device, "create_texture", lambda **kwargs: texture)
        device.fail_allocation = 6

        with pytest.raises(MemoryError, match="injected allocation failure"):
            owner.canary()

        assert texture.destroyed

    @pytest.mark.parametrize("valid", [True, False])
    def test_validates_postprocess_readback(self, owner, monkeypatch, valid):
        device = owner.device
        expected = []

        def write_texture(target, pixels, layout, size):
            from printstash_core.mesh.rasterizer import postprocess_rgba

            expected.append(postprocess_rgba(pixels.tobytes(), *owner.size[:2]).rgba)

        device.queue.write_texture = write_texture
        monkeypatch.setattr(
            Buffer, "read_mapped", lambda self: expected[-1] if valid else b"invalid"
        )
        if valid:
            assert owner.canary() is None
        else:
            with pytest.raises(ValueError, match="compute_postprocess_canary"):
                owner.canary()
            owner.close()
        assert all(buffer.destroyed for buffer in device.buffers)
