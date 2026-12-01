"""When to fetch the VATSIM feed next. No Home Assistant imports; plain inputs.

The feed is regenerated about every 15 s, and a new snapshot becomes fetchable some seconds
after its own timestamp (measured on one system: never fresher than about 12 s). Fetching on a
fixed 18 s timer skipped about one snapshot in six and drifted against the feed, so the map was
on average about 30 s behind. FeedClock instead aims each fetch at the moment the next snapshot
should have become fetchable, and never fetches sooner than min_interval after the last one.

How long a snapshot takes to become fetchable is not known in advance and includes any clock
difference between the feed server and this machine, so it is learned from the snapshot each
fetch was aimed at: a fetch that got an older one came too early and moves the aim later; a long
run of fetches that each got the one aimed at moves it slightly earlier, to find out whether it
can be. A fetch that got a newer one than aimed (it was held back by the 15 s minimum) says
nothing about the aim and changes nothing.

Times are wall-clock seconds (time.time()), because they are compared with the feed's own
timestamp. Nothing here measures elapsed time for a hold.
"""
import math
from typing import Optional

FEED_REGEN_SECONDS = 15.0
# Fetching sooner than every 15 s is against VATSIM's guidance for the data feed.
MIN_FETCH_INTERVAL_SECONDS = 15.0
# Starting aim, seconds after a snapshot's timestamp: just above the freshest age measured.
DEFAULT_VISIBLE_AFTER_SECONDS = 14.0
VISIBLE_AFTER_FLOOR_SECONDS = 2.0
# Above this the aim no longer matters: a feed this late is caught by the staleness check.
VISIBLE_AFTER_CEILING_SECONDS = 30.0
STEP_LATER_SECONDS = 1.0
STEP_EARLIER_SECONDS = 0.5
# New snapshots in a row before trying 0.5 s earlier: about 5 minutes at 15 s.
PROBE_EARLIER_AFTER = 20


class FeedClock:
    def __init__(self, regen_seconds: float = FEED_REGEN_SECONDS,
                 min_interval_seconds: float = MIN_FETCH_INTERVAL_SECONDS,
                 visible_after_seconds: float = DEFAULT_VISIBLE_AFTER_SECONDS) -> None:
        self.regen = float(regen_seconds)
        self.min_interval = float(min_interval_seconds)
        self.visible_after = float(visible_after_seconds)
        self.last_snapshot_ts: Optional[float] = None
        self.repeats = 0          # fetches that returned the snapshot already seen
        self._aimed_ts: Optional[float] = None
        self._hits_in_a_row = 0

    def observe(self, feed_ts: float) -> bool:
        """Record a fetched snapshot's timestamp. True when it is a new snapshot."""
        new = self.last_snapshot_ts is None or feed_ts > self.last_snapshot_ts
        if not new:
            self.repeats += 1
        aimed, self._aimed_ts = self._aimed_ts, None
        if aimed is not None:
            # Snapshot stamps can wobble by a fraction of a second, so "the one aimed at" is
            # anything within a third of a period of it.
            if feed_ts < aimed - self.regen / 3:
                self._hits_in_a_row = 0
                self.visible_after = min(self.visible_after + STEP_LATER_SECONDS, VISIBLE_AFTER_CEILING_SECONDS)
            elif feed_ts <= aimed + self.regen / 3:
                self._hits_in_a_row += 1
                if self._hits_in_a_row >= PROBE_EARLIER_AFTER:
                    self._hits_in_a_row = 0
                    self.visible_after = max(self.visible_after - STEP_EARLIER_SECONDS, VISIBLE_AFTER_FLOOR_SECONDS)
        if new:
            self.last_snapshot_ts = feed_ts
        return new

    def delay(self, now: float) -> float:
        """Seconds from now to the next fetch: the first moment a snapshot after the last one
        seen should be fetchable, and never less than min_interval."""
        if self.last_snapshot_ts is None:
            return self.min_interval
        earliest = now + self.min_interval
        first_due = self.last_snapshot_ts + self.regen + self.visible_after
        # Whole regeneration periods to skip so the aim is not before the earliest allowed time.
        periods = max(0, math.ceil((earliest - first_due) / self.regen))
        self._aimed_ts = self.last_snapshot_ts + self.regen * (1 + periods)
        return max(self.min_interval, first_due + periods * self.regen - now)
