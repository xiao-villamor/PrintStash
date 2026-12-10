"""How often printer telemetry is sampled, shared by configuration and storage."""

from enum import StrEnum

# Every sample recorded before the interval became configurable was taken every
# 5 seconds. A stored sample with no interval of its own covers this long.
LEGACY_SAMPLE_SECONDS = 5


class TelemetryInterval(StrEnum):
    """The sampling interval an administrator can choose.

    Each sample is one Job and one row per printer, so the interval sets the
    idle cost of telemetry: 5 s is twelve Jobs a minute, 60 s is one.
    """

    SECONDS_5 = "5s"
    SECONDS_15 = "15s"
    SECONDS_30 = "30s"
    SECONDS_60 = "60s"

    @property
    def seconds(self) -> int:
        return int(self.value.removesuffix("s"))

    @property
    def cron(self) -> str:
        """A cron firing once per interval; a sixth field is seconds (croniter)."""
        if self.seconds == 60:
            return "* * * * *"
        return f"* * * * * */{self.seconds}"


DEFAULT_TELEMETRY_INTERVAL = TelemetryInterval.SECONDS_30
LONGEST_SAMPLE_SECONDS = max(interval.seconds for interval in TelemetryInterval)
