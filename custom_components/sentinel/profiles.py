"""Per-plant half-hour profiles for the per-phase planner.

Each plant + phase is its own system (no net metering), so the planner needs,
for each plant, its own half-hour **load** and its own share of the site's
**solar**. Solcast is one site covering both arrays; plant 1's array comes on
late and hangs on late, plant 2's the opposite, so each plant's PV is planned
as `Solcast total × that plant's learned share for that half-hour`.

Pure Python (no Home Assistant imports) so it can be tested offline. The HA side
(`learning.PlantLearner`) feeds it live readings each cycle and recorder history
for backfill, and persists the day records.

How it learns:

- Each day is integrated half-hour by half-hour: kWh of load and PV per plant,
  how many seconds of the half-hour were actually observed, and whether any of
  it was **export-limited** (an export limit below full, or the DNSP ~7 kW
  ceiling reached, while that plant's pack was full — solar was being thrown
  away, so the split between plants is not the true split).
- At rollover the day becomes a record: per-plant load per half-hour (scaled up
  to the full half-hour if part was missed; `None` if too little was seen) and
  plant 1's PV share per half-hour (`None` without real sun, or if limited).
  A day observed for less than `MIN_DAY_COVERAGE` is skipped, not zeroed.
- Profiles are **recency-weighted** averages over the kept days (weight
  `DECAY ** age`), so they track sunrise/sunset drift and habit changes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

SLOTS_PER_DAY = 48
SLOT_SECONDS = 1800

MAX_DAYS = 21           # day records kept
DECAY = 0.85            # weight of a day = DECAY ** age_in_days (half-life ~4 days)
MAX_GAP_SECONDS = 300   # never integrate across a longer gap (restart, dropout)
MIN_SLOT_COVERAGE_S = 600     # a half-hour needs this much observation to count
MIN_DAY_COVERAGE = 0.75       # fraction of the day observed for the day to count
MIN_SHARE_PV_KWH = 0.25       # site PV in a half-hour before its share is learned
FULL_SOC = 97.0               # pack this full + export limited ⇒ PV was curtailed
LIMIT_TOLERANCE_KW = 0.1      # export limit this far under full counts as limited
DEFAULT_SHARE = 0.5           # plant 1's share before anything is learned


def slot_of(local: datetime) -> int:
    """Half-hour index (0–47) of a local time."""
    return local.hour * 2 + (1 if local.minute >= 30 else 0)


@dataclass
class Sample:
    """One reading of both plants. Powers in kW; `limited` per plant is whether
    that plant's solar may have been thrown away (see `is_limited`)."""

    load: tuple[float | None, float | None]
    pv: tuple[float | None, float | None]
    limited: bool = False


def is_limited(
    soc: float | None,
    export_limit_kw: float | None,
    export_kw: float | None,
    *,
    full_limit_kw: float,
    ceiling_kw: float,
) -> bool:
    """Whether a plant's solar may have been curtailed at this moment: its pack
    is (nearly) full, so surplus solar can only go to the grid, and the grid
    path is capped — by an export limit set below full (SOLAR_CURTAIL, a
    planned export rate, REBALANCE's 0 kW leg) or by the DNSP export ceiling."""
    if soc is None or soc < FULL_SOC:
        return False
    if export_limit_kw is not None and export_limit_kw < full_limit_kw - LIMIT_TOLERANCE_KW:
        return True
    return export_kw is not None and export_kw >= ceiling_kw


@dataclass
class DayAccumulator:
    """One local day being integrated."""

    day: str
    load: list[list[float]] = field(
        default_factory=lambda: [[0.0] * SLOTS_PER_DAY, [0.0] * SLOTS_PER_DAY])
    pv: list[list[float]] = field(
        default_factory=lambda: [[0.0] * SLOTS_PER_DAY, [0.0] * SLOTS_PER_DAY])
    seen: list[float] = field(default_factory=lambda: [0.0] * SLOTS_PER_DAY)
    limited: list[bool] = field(default_factory=lambda: [False] * SLOTS_PER_DAY)

    def add(self, slot: int, seconds: float, s: Sample) -> None:
        """Hold sample `s` for `seconds` within half-hour `slot`."""
        if None in s.load or None in s.pv:
            return  # a plant unreadable: this stretch is missing, not zero
        h = seconds / 3600.0
        for p in (0, 1):
            self.load[p][slot] += max(0.0, s.load[p]) * h
            self.pv[p][slot] += max(0.0, s.pv[p]) * h
        self.seen[slot] += seconds
        if s.limited:
            self.limited[slot] = True

    def coverage(self) -> float:
        return sum(min(v, SLOT_SECONDS) for v in self.seen) / (SLOTS_PER_DAY * SLOT_SECONDS)

    def finish(self) -> dict | None:
        """The day as a record, or None if too little of it was observed."""
        if self.coverage() < MIN_DAY_COVERAGE:
            return None
        load: list[list[float | None]] = [[], []]
        share: list[float | None] = []
        for i in range(SLOTS_PER_DAY):
            seen = min(self.seen[i], SLOT_SECONDS)
            if seen < MIN_SLOT_COVERAGE_S:
                load[0].append(None)
                load[1].append(None)
                share.append(None)
                continue
            scale = SLOT_SECONDS / seen
            load[0].append(round(self.load[0][i] * scale, 4))
            load[1].append(round(self.load[1][i] * scale, 4))
            total = (self.pv[0][i] + self.pv[1][i]) * scale
            if total >= MIN_SHARE_PV_KWH and not self.limited[i]:
                share.append(round(self.pv[0][i] / (self.pv[0][i] + self.pv[1][i]), 4))
            else:
                share.append(None)
        return {"day": self.day, "load": load, "share": share}


def integrate(events, tz, *, start_day: str | None = None) -> list[dict]:
    """Integrate a time-ordered stream of `(utc datetime, Sample)` readings
    into day records (each reading held until the next, gaps over
    MAX_GAP_SECONDS dropped, split at half-hour boundaries). Days before
    `start_day` (ISO) are ignored. The last, unfinished day is not returned."""
    days: dict[str, DayAccumulator] = {}
    prev_t: datetime | None = None
    prev_s: Sample | None = None
    for t, s in events:
        if prev_t is not None and 0 < (t - prev_t).total_seconds() <= MAX_GAP_SECONDS:
            _hold(days, prev_t, t, prev_s, tz)
        prev_t, prev_s = t, s
    order = sorted(days)
    out = []
    for d in order[:-1]:
        if start_day and d < start_day:
            continue
        rec = days[d].finish()
        if rec:
            out.append(rec)
    return out


def _hold(days: dict, a: datetime, b: datetime, s: Sample, tz) -> None:
    """Credit sample `s` over [a, b), split at half-hour boundaries."""
    t = a
    while t < b:
        local = t.astimezone(tz)
        boundary = local.replace(
            minute=30 if local.minute < 30 else 0, second=0, microsecond=0,
        )
        if local.minute >= 30:
            boundary += timedelta(hours=1)
        nxt = min(b, boundary.astimezone(b.tzinfo))
        if nxt <= t:  # DST fold: wall-clock boundary maps behind us
            nxt = min(b, t + timedelta(seconds=SLOT_SECONDS))
        day = local.date().isoformat()
        acc = days.get(day)
        if acc is None:
            acc = days[day] = DayAccumulator(day)
        acc.add(slot_of(local), (nxt - t).total_seconds(), s)
        t = nxt


def _weights(records: list[dict]) -> list[float]:
    n = len(records)
    return [DECAY ** (n - 1 - k) for k in range(n)]


def load_profile(records: list[dict], plant: int) -> list[float] | None:
    """Recency-weighted kWh per half-hour for one plant (0 or 1), or None
    with no records. A half-hour never observed borrows its neighbours."""
    if not records:
        return None
    w = _weights(records)
    out: list[float | None] = []
    for i in range(SLOTS_PER_DAY):
        num = den = 0.0
        for rec, wk in zip(records, w):
            v = rec["load"][plant][i]
            if v is not None:
                num += wk * v
                den += wk
        out.append(num / den if den else None)
    return _fill(out, 0.0)


def share_profile(records: list[dict]) -> list[float]:
    """Recency-weighted share of site PV from plant 1 per half-hour (plant 2's
    is 1 − this). Half-hours never learned (night, or always limited) take the
    nearest learned half-hour; with nothing learned, an even split."""
    w = _weights(records)
    out: list[float | None] = []
    for i in range(SLOTS_PER_DAY):
        num = den = 0.0
        for rec, wk in zip(records, w):
            v = rec["share"][i]
            if v is not None:
                num += wk * v
                den += wk
        out.append(num / den if den else None)
    return _fill(out, DEFAULT_SHARE)


def _fill(values: list[float | None], default: float) -> list[float]:
    """Fill gaps from the nearest known half-hour (earlier wins a tie)."""
    known = [i for i, v in enumerate(values) if v is not None]
    if not known:
        return [default] * len(values)
    out = []
    for i, v in enumerate(values):
        if v is not None:
            out.append(v)
        else:
            j = min(known, key=lambda k: (abs(k - i), k))
            out.append(values[j])
    return out


def add_record(records: list[dict], rec: dict | None) -> list[dict]:
    """Append a finished day (replacing one with the same date), keep MAX_DAYS."""
    if rec is None:
        return records
    kept = [r for r in records if r["day"] != rec["day"]]
    kept.append(rec)
    kept.sort(key=lambda r: r["day"])
    return kept[-MAX_DAYS:]
