"""Virtual monotonic clock for tests whose polling I/O is already simulated."""
from decimal import Decimal


class PollClock:
    """Advance only on requested sleeps, never patch the process-wide time module."""

    def __init__(self):
        self.elapsed = Decimal("0")

    def monotonic(self):
        return float(self.elapsed)

    def sleep(self, seconds):
        if seconds < 0:
            raise ValueError("negative sleep")
        self.elapsed += Decimal(str(seconds))
