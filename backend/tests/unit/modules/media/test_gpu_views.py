"""View workspace and bounded reduction contracts, independent of hardware."""

import sys

import numpy as np
import pytest
from printstash_core.mesh.preview_profile import (
    DEFAULT_APPEARANCE,
    MATTE_LIGHTING,
    STUDIO_LOOKS,
)

from app.modules.media.gpu_render_layout import (
    VIEW_WORKSPACE_BYTES,
    bounds_scratch_sizes,
)
from app.modules.media.gpu_views import ViewPipeline, frame_config
from tests.fakes.gpu_device import API, Device


@pytest.fixture
def device(monkeypatch):
    monkeypatch.setitem(sys.modules, "wgpu", API)
    return Device()


class TestViewPreparation:
    @pytest.mark.parametrize(
        ("count", "expected"),
        [(3, ()), (64, ()), (65, (64,)), (4096, (2048,)), (4097, (2080, 64))],
    )
    def test_bounds_reduction_charges_every_intermediate_level(self, count, expected):
        assert bounds_scratch_sizes(count) == expected

    def test_aligns_camera_configuration_slots(self):
        automatic = frame_config(None, 400, 300, False)
        explicit = frame_config(np.eye(3), 400, 300, True)
        assert len(automatic) == len(explicit) == 256
        auto = np.frombuffer(automatic, dtype="<f4").reshape(16, 4)
        fixed = np.frombuffer(explicit, dtype="<f4").reshape(16, 4)
        np.testing.assert_array_equal(fixed[:3, :3], np.eye(3))
        assert auto[3, 3] == 1 and fixed[3, 3] == 0
        studio = STUDIO_LOOKS[DEFAULT_APPEARANCE.look].lighting
        assert auto[5, 0] == pytest.approx(studio.ambient)
        assert fixed[5, 0] == pytest.approx(MATTE_LIGHTING.ambient)
        assert auto[6, 3] == 1 and fixed[6, 3] == 0
        assert auto[12, 3] == 1 and fixed[12, 3] == 0
        assert VIEW_WORKSPACE_BYTES == 8 * 256 * 2

    def test_camera_binds_only_live_ranges_for_a_later_view(self, device):
        pipeline = ViewPipeline(device)
        model = device.create_buffer(size=32, usage=128)
        positions = device.create_buffer(size=65 * 12, usage=128)
        target = device.create_buffer(size=32, usage=128)
        scratch = device.create_buffer(size=2048, usage=128)
        configs = device.create_buffer(size=512, usage=64)
        frames = device.create_buffer(size=512, usage=128 | 64)

        pipeline.encode_camera(
            device.create_command_encoder(),
            model,
            positions,
            65,
            target,
            [scratch],
            configs,
            frames,
            1,
        )

        config = {"buffer": configs, "offset": 256, "size": 224}
        frame = {"buffer": frames, "offset": 256, "size": 224}
        live = {"buffer": scratch, "size": 64}
        assert [
            {entry["binding"]: entry["resource"] for entry in group["entries"]}
            for group in device.groups
        ] == [
            {0: {"buffer": model}, 1: config, 2: frame},
            {0: {"buffer": positions}, 1: live, 2: frame},
            {0: live, 1: {"buffer": target, "size": 32}},
            {0: {"buffer": target}, 1: frame},
        ]

    def test_large_reduction_uses_bounded_two_dimensional_dispatch(self, device):
        device.limits["max-compute-workgroups-per-dimension"] = 4
        pipeline = ViewPipeline(device)
        positions = device.create_buffer(size=640 * 12, usage=128)
        scratch = [
            device.create_buffer(size=size, usage=128)
            for size in bounds_scratch_sizes(640)
        ]
        target = device.create_buffer(size=32, usage=128)
        pipeline.encode_bounds(
            device.create_command_encoder(), positions, 640, target, scratch
        )
        assert device.dispatches == [(4, 3, 1), (1, 1, 1)]
