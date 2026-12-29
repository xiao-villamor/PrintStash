"""A CPU session for a process that holds one model of its own and nothing else."""

from pathlib import Path

import onnxruntime as ort


def open_session(model: Path) -> ort.InferenceSession:
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    return ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])
