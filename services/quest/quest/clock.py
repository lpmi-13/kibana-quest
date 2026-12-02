"""The 30-minute repair clock, frozen while a possible recovery is checked."""

from dataclasses import dataclass


@dataclass
class IncidentClock:
    limit: float = 30 * 60
    stability: float = 2 * 60
    phase: str = "preparing"
    elapsed: float = 0.0
    active_since: float | None = None
    checking_since: float | None = None

    def page(self, now: float):
        if self.phase != "preparing":
            raise ValueError("incident already started")
        self.phase = "active"
        self.active_since = now

    def tick(self, now: float, recovered: bool):
        if self.phase == "active" and recovered:
            self.elapsed += max(0.0, now - self.active_since)
            self.active_since = None
            self.checking_since = now
            self.phase = "checking"
        elif self.phase == "checking":
            if not recovered:
                self.active_since = now
                self.checking_since = None
                self.phase = "active"
            elif now - self.checking_since >= self.stability:
                self.phase = "resolved" if self.elapsed <= self.limit else "resolved_late"

    def give_up(self):
        if self.phase in {"active", "checking"}:
            self.phase = "given_up"

    def setup_failed(self):
        if self.phase == "preparing":
            self.phase = "setup_failed"

    def used(self, now: float):
        return self.elapsed + (max(0.0, now - self.active_since) if self.phase == "active" else 0.0)

    def remaining(self, now: float):
        return max(0.0, self.limit - self.used(now))

    @property
    def ended(self):
        return self.phase in {"resolved", "resolved_late", "given_up", "setup_failed"}
