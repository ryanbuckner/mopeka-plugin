"""Usage estimate and movement detection for Mopeka tank devices.

Pure Python, no Indigo imports.
"""

import json
import os

DAY = 86400.0


class UsageTracker:
    """Estimates propane use per day and days remaining from level history.

    Keeps one sample every 30 minutes for keep_days days (0 keeps everything).
    The usage rate is worked out from all kept history. A jump up of more
    than 10 points is treated as a refill or tank swap: it starts a new
    segment, but earlier segments are kept. The usage rate is a single slope
    fitted across all segments, each with its own starting level, so a refill
    doesn't reset or distort it.
    """

    # Bump when the percent calculation changes, so old history (in the old
    # scale) is discarded instead of showing up as a jump in level
    FORMULA_VERSION = 2

    SAMPLE_SECONDS = 1800
    MIN_SPAN_DAYS = 2           # total time covered by segments, refills excluded
    MIN_SAMPLES = 12
    REFILL_JUMP = 10.0          # percent
    REFILL_LOOKBACK = 4         # samples compared when checking for a refill
    NO_USE_PER_DAY = 0.25       # percent per day; below this counts as not in use

    def __init__(self, path=None, keep_days=0):
        self.path = path
        self.keep_days = keep_days
        self.samples = []       # [[epoch, percent, segment], ...]
        self.refilled = False
        self._load()

    @property
    def segment(self):
        return self.samples[-1][2] if self.samples else 0

    def _load(self):
        if not self.path:
            return
        try:
            with open(self.path) as f:
                data = json.load(f)
            if data.get("formula") != self.FORMULA_VERSION:
                self.samples = []
                return
            samples = []
            for entry in data.get("samples", []):
                seg = int(entry[2]) if len(entry) > 2 else 0
                samples.append([float(entry[0]), float(entry[1]), seg])
            self.samples = samples
        except (OSError, ValueError, TypeError, IndexError):
            self.samples = []

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(tmp, "w") as f:
                json.dump({"formula": self.FORMULA_VERSION, "samples": self.samples}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def delete(self):
        self.samples = []
        if self.path:
            try:
                os.remove(self.path)
            except OSError:
                pass

    def add(self, when, percent):
        """Record a reading. Returns True if a sample was stored.

        Sets self.refilled to True when this reading looked like a refill or
        tank swap. The history is kept; the reading starts a new segment.
        """
        self.refilled = False
        if self.samples and when < self.samples[-1][0]:
            # The clock went backwards; drop samples that are now in the future
            self.samples = [s for s in self.samples if s[0] <= when]
        segment = self.segment
        if self.samples:
            last_t, last_p, _seg = self.samples[-1]
            # Compare against the highest of the last few readings in this
            # segment, so one bad low reading followed by a normal one isn't
            # mistaken for a refill
            recent = [s[1] for s in self.samples[-self.REFILL_LOOKBACK:] if s[2] == segment]
            reference = max(recent) if recent else last_p
            if percent - reference > self.REFILL_JUMP:
                segment += 1
                self.refilled = True
            elif when - last_t < self.SAMPLE_SECONDS:
                return False
        # Rounded to keep the file small: whole seconds, hundredths of a percent
        self.samples.append([int(round(when)), round(float(percent), 2), segment])
        if self.keep_days and self.keep_days > 0:
            cutoff = when - self.keep_days * DAY
            self.samples = [s for s in self.samples if s[0] >= cutoff]
        self._save()
        return True

    def estimate(self, percent_now):
        """Return (status, percent_per_day, days_remaining).

        status is "collecting", "noRecentUse" or "ok". The numbers are None
        when they can't be estimated.
        """
        segments = {}
        for t, p, seg in self.samples:
            segments.setdefault(seg, []).append((t / DAY, p))
        usable = [pts for pts in segments.values() if len(pts) >= 2]
        count = sum(len(pts) for pts in usable)
        span = sum(pts[-1][0] - pts[0][0] for pts in usable)
        if count < self.MIN_SAMPLES or span < self.MIN_SPAN_DAYS:
            return "collecting", None, None
        # Common slope, separate intercept per segment
        sxy = sxx = 0.0
        for pts in usable:
            mx = sum(x for x, _ in pts) / len(pts)
            my = sum(y for _, y in pts) / len(pts)
            sxx += sum((x - mx) ** 2 for x, _ in pts)
            sxy += sum((x - mx) * (y - my) for x, y in pts)
        if sxx <= 0:
            return "collecting", None, None
        use = -sxy / sxx
        if use < self.NO_USE_PER_DAY:
            return "noRecentUse", max(use, 0.0), None
        return "ok", use, max(percent_now, 0.0) / use


def _axis_distance(a, b):
    """Distance between two raw 0-255 accelerometer readings, allowing wraparound."""
    d = abs(int(a) - int(b)) % 256
    return min(d, 256 - d)


class MovementDetector:
    """Flags when the sensor's tilt changes, for example if it is knocked off
    the tank or the tank is moved.

    moved turns on when the position differs from the settled position by more
    than the threshold, and turns off again when the sensor returns or has sat
    still in its new position for settle_seconds.
    """

    def __init__(self, threshold=10, settle_seconds=600):
        self.threshold = threshold
        self.settle_seconds = settle_seconds
        self.baseline = None
        self.candidate = None
        self.candidate_since = None
        self.moved = False

    def _distance(self, p, q):
        return max(_axis_distance(p[0], q[0]), _axis_distance(p[1], q[1]))

    def update(self, when, x, y):
        pos = (x, y)
        if self.baseline is None:
            self.baseline = pos
            self.moved = False
            return self.moved
        if self._distance(pos, self.baseline) <= self.threshold:
            self.moved = False
            self.candidate = None
            return self.moved
        self.moved = True
        if self.candidate is None or self._distance(pos, self.candidate) > self.threshold:
            self.candidate = pos
            self.candidate_since = when
        elif when - self.candidate_since >= self.settle_seconds:
            self.baseline = self.candidate
            self.candidate = None
            self.moved = False
        return self.moved
