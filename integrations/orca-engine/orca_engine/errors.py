"""Small stable failure vocabulary for the supervising PrintStash Job."""

from enum import StrEnum


class Code(StrEnum):
    INVALID_SOURCE = "invalid_source"
    INVALID_PLATE = "invalid_plate"
    UNSUPPORTED_COLOR = "unsupported_color"
    NEEDS_SUPPORT = "needs_support"
    LAYER_MISMATCH = "layer_mismatch"
    INCOMPATIBLE = "incompatible"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"


class Refusal(Exception):
    def __init__(self, code: Code, diagnostic: str):
        self.code = code
        super().__init__(diagnostic)
