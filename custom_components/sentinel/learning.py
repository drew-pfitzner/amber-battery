"""Rolling load learner for Sentinel.

Learns how much energy the site consumes in each of three daily windows —
morning peak, solar-hours daytime, and evening peak — as a trailing N-day
average. GRID_CHARGE uses these to size its targets automatically, so the system
self-tunes across the seasons instead of relying on hand-set numbers:

- evening peak load  → how full to be by the evening peak (evening target)
- morning peak load  → the overnight floor that guarantees morning-peak cover
- daytime load       → the solar headroom to leave overnight (surplus = PV − this)

State is integrated from the combined load-power reading each coordinator cycle
and persisted with a Store so it survives restarts.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from . import profiles as prof

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
MAX_DAYS = 14  # trailing window length for the rolling average

# Learning windows (local hour bands). Fixed clock bands keep the learned
# magnitudes stable day to day; the trailing average captures the seasonal drift.
SLOTS_PER_DAY = 48  # half-hour load profile, for the forecast planner

MORNING_BAND = (6, 9)    # morning peak
DAYTIME_BAND = (9, 16)   # solar hours
EVENING_BAND = (16, 22)  # evening peak

# Ignore integration across gaps longer than this (e.g. a restart) so a long dt
# never dumps a phantom slab of energy into a bucket. 2× the 30 s cycle + margin.
MAX_GAP_SECONDS = 300
# Persist at least this often (plus on every day rollover) so a mid-day restart
# loses at most this much of the current day's partial accumulation.
SAVE_INTERVAL_SECONDS = 600


def _slot_of(when: datetime) -> int:
    """Half-hour index (0–47) of a local time."""
    return when.hour * 2 + (1 if when.minute >= 30 else 0)


def _band_of(hour: int) -> str | None:
    """Map a local hour to its learning window, or None if outside all of them."""
    if MORNING_BAND[0] <= hour < MORNING_BAND[1]:
        return "morning"
    if DAYTIME_BAND[0] <= hour < DAYTIME_BAND[1]:
        return "daytime"
    if EVENING_BAND[0] <= hour < EVENING_BAND[1]:
        return "evening"
    return None


class LoadLearner:
    """Trailing per-window daily energy learner, persisted via Store."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store = Store(hass, STORAGE_VERSION, f"{DOMAIN}_learning_{entry_id}")
        self._loaded = False
        self._history: dict[str, list[float]] = {
            "morning": [], "daytime": [], "evening": [],
        }
        self._partial: dict[str, float] = {
            "morning": 0.0, "daytime": 0.0, "evening": 0.0,
        }
        # Half-hour profile: one 48-value day per entry, plus today's partial.
        self._slot_history: list[list[float]] = []
        self._slot_partial: list[float] = [0.0] * SLOTS_PER_DAY
        self._current_day: str | None = None
        self._last_ts: datetime | None = None
        self._last_save_ts: datetime | None = None
        # Whether the current day has integrated any real energy yet. Guards the
        # rollover so a day we never actually observed (stale-store phantom day,
        # or a deploy at/near midnight) is not stamped into history as a
        # misleading ~0 kWh "learned day" that would override the seeds.
        self._day_had_data: bool = False

    async def async_load(self) -> None:
        """Load persisted state once. Idempotent — safe to call every cycle."""
        if self._loaded:
            return
        data = await self._store.async_load()
        if data:
            hist = data.get("history", {})
            self._history = {
                k: [float(v) for v in hist.get(k, [])][-MAX_DAYS:]
                for k in self._history
            }
            partial = data.get("partial", {})
            self._partial = {
                k: float(partial.get(k, 0.0)) for k in self._partial
            }
            self._current_day = data.get("current_day")
            self._slot_history = [
                [float(v) for v in day][:SLOTS_PER_DAY]
                for day in data.get("slot_history", [])
                if len(day) == SLOTS_PER_DAY
            ][-MAX_DAYS:]
            sp = data.get("slot_partial") or []
            if len(sp) == SLOTS_PER_DAY:
                self._slot_partial = [float(v) for v in sp]
        self._loaded = True
        _LOGGER.debug(
            "LoadLearner loaded: %d days evening history, current_day=%s",
            len(self._history["evening"]), self._current_day,
        )

    async def _async_save(self) -> None:
        await self._store.async_save({
            "history": self._history,
            "partial": self._partial,
            "current_day": self._current_day,
            "slot_history": self._slot_history,
            "slot_partial": [round(v, 4) for v in self._slot_partial],
        })

    async def async_record(self, now: datetime, load_kw: float | None) -> None:
        """Integrate one cycle's energy into the current window's daily bucket.

        Rolls the previous day's partials into the trailing history on a date
        change, and persists periodically so an intra-day restart loses little.
        """
        if not self._loaded:
            return

        today = now.date().isoformat()
        if self._current_day is None:
            self._current_day = today

        if today != self._current_day:
            # Only record a day we actually observed. A phantom day (stale store
            # rolled over on the first post-deploy cycle, or a deploy right at
            # midnight) would otherwise append a ~0 kWh entry that silently
            # overrides the seed fallback in _avg().
            if self._day_had_data:
                for key in self._history:
                    self._history[key].append(round(self._partial[key], 3))
                    self._history[key] = self._history[key][-MAX_DAYS:]
                self._slot_history.append(
                    [round(v, 4) for v in self._slot_partial]
                )
                self._slot_history = self._slot_history[-MAX_DAYS:]
                _LOGGER.debug(
                    "LoadLearner rollover %s -> %s (recorded)",
                    self._current_day, today,
                )
            else:
                _LOGGER.debug(
                    "LoadLearner rollover %s -> %s (skipped, no data)",
                    self._current_day, today,
                )
            for key in self._partial:
                self._partial[key] = 0.0
            self._slot_partial = [0.0] * SLOTS_PER_DAY
            self._current_day = today
            self._day_had_data = False
            self._last_ts = None  # don't integrate across the rollover boundary
            await self._async_save()
            self._last_save_ts = now

        if self._last_ts is not None and load_kw is not None:
            dt_seconds = (now - self._last_ts).total_seconds()
            if 0 < dt_seconds <= MAX_GAP_SECONDS:
                kwh = load_kw * (dt_seconds / 3600.0)
                band = _band_of(now.hour)
                if band is not None:
                    self._partial[band] += kwh
                self._slot_partial[_slot_of(now)] += kwh
                self._day_had_data = True
        self._last_ts = now

        if (
            self._last_save_ts is None
            or (now - self._last_save_ts).total_seconds() >= SAVE_INTERVAL_SECONDS
        ):
            await self._async_save()
            self._last_save_ts = now

    async def async_backfill(
        self,
        hass: HomeAssistant,
        load_entities: list[str],
        now: datetime,
    ) -> int:
        """Seed history from recorder so the learner is useful immediately.

        Integrates the last MAX_DAYS of recorded load power for the given
        entities into per-day / per-window kWh, then overwrites the trailing
        history with the complete days found (today is partial, so excluded).
        Returns the number of complete days written. This lets the operator
        expedite learning instead of waiting a fortnight for it to accrue.
        """
        # Imported lazily: recorder is an optional core component and we only
        # need it for this one-shot operation.
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.history import (
            state_changes_during_period,
        )

        await self.async_load()

        start = dt_util.as_utc(now) - timedelta(days=MAX_DAYS + 1)
        end = dt_util.as_utc(now)

        # buckets[date_iso][band] = kwh, summed across all load entities.
        buckets: dict[str, dict[str, float]] = {}
        slot_buckets: dict[str, list[float]] = {}

        def _band_energy(states: list, scale: float) -> None:
            prev_t: datetime | None = None
            prev_v: float | None = None
            for st in states:
                try:
                    value = float(st.state) * scale
                except (ValueError, TypeError):
                    value = None
                ts = st.last_changed
                if (
                    prev_t is not None
                    and prev_v is not None
                    and prev_v >= 0
                ):
                    dt_seconds = (ts - prev_t).total_seconds()
                    if 0 < dt_seconds <= MAX_GAP_SECONDS:
                        # The prior value was held over [prev_t, ts); attribute
                        # its energy to that interval's local day and window.
                        local = dt_util.as_local(prev_t)
                        day = local.date().isoformat()
                        kwh = prev_v * (dt_seconds / 3600.0)
                        day_bucket = buckets.setdefault(
                            day, {"morning": 0.0, "daytime": 0.0, "evening": 0.0},
                        )
                        band = _band_of(local.hour)
                        if band is not None:
                            day_bucket[band] += kwh
                        slot_buckets.setdefault(
                            day, [0.0] * SLOTS_PER_DAY,
                        )[_slot_of(local)] += kwh
                prev_t, prev_v = ts, value

        recorder = get_instance(hass)
        for entity_id in load_entities:
            # Unit sanity: live code treats consumed_power as kW. If the sensor
            # reports W, scale so integrated energy stays in kWh.
            scale = 1.0
            cur = hass.states.get(entity_id)
            if cur is not None and cur.attributes.get("unit_of_measurement") == "W":
                scale = 0.001
            history = await recorder.async_add_executor_job(
                state_changes_during_period, hass, start, end, entity_id,
            )
            _band_energy(history.get(entity_id, []), scale)

        today = now.date().isoformat()
        complete_days = sorted(d for d in buckets if d != today)
        complete_days = complete_days[-MAX_DAYS:]
        if not complete_days:
            _LOGGER.warning(
                "LoadLearner backfill found no complete days of recorder "
                "history for %s", load_entities,
            )
            return 0

        for key in self._history:
            self._history[key] = [
                round(buckets[d][key], 3) for d in complete_days
            ]
        self._slot_history = [
            [round(v, 4) for v in slot_buckets.get(d, [0.0] * SLOTS_PER_DAY)]
            for d in complete_days
        ]
        self._slot_partial = [0.0] * SLOTS_PER_DAY
        # Keep accumulating today's partial live rather than double-counting it.
        self._current_day = today
        self._day_had_data = False
        self._last_ts = None
        for key in self._partial:
            self._partial[key] = 0.0
        await self._async_save()
        _LOGGER.info(
            "LoadLearner backfill wrote %d days (morning=%.1f daytime=%.1f "
            "evening=%.1f kWh avg)",
            len(complete_days),
            self.morning_kwh(0.0), self.daytime_kwh(0.0), self.evening_kwh(0.0),
        )
        return len(complete_days)

    def _avg(self, key: str, seed: float) -> float:
        """Trailing average for a window, or the seed until any full day exists."""
        values = self._history.get(key, [])
        if values:
            return sum(values) / len(values)
        return seed

    def morning_kwh(self, seed: float) -> float:
        return self._avg("morning", seed)

    def daytime_kwh(self, seed: float) -> float:
        return self._avg("daytime", seed)

    def evening_kwh(self, seed: float) -> float:
        return self._avg("evening", seed)

    @property
    def days_learned(self) -> int:
        """Number of complete days in the trailing history."""
        return len(self._history["evening"])

    def slot_profile(self, seeds: dict[str, float], night_kw: float) -> list[float]:
        """kWh per half-hour of the day (48 values), local time.

        Trailing average of the learned half-hour days. Until a full day with
        the profile exists, spread each band's learned (or seed) kWh evenly over
        its half-hours, with `night_kw` held flat outside the bands.
        """
        if self._slot_history:
            n = len(self._slot_history)
            return [
                sum(day[i] for day in self._slot_history) / n
                for i in range(SLOTS_PER_DAY)
            ]
        out = [night_kw * 0.5] * SLOTS_PER_DAY
        for key, (a, b) in (
            ("morning", MORNING_BAND), ("daytime", DAYTIME_BAND),
            ("evening", EVENING_BAND),
        ):
            per = self._avg(key, seeds.get(key, 0.0)) / ((b - a) * 2)
            for i in range(a * 2, b * 2):
                out[i] = per
        return out

    @property
    def profile_days(self) -> int:
        """Days in the half-hour profile history."""
        return len(self._slot_history)


class PlantLearner:
    """Per-plant half-hour load and PV-share learner for the per-phase planner.

    The learning itself lives in `profiles.py` (pure, tested offline); this
    class feeds it one reading of both plants per coordinator cycle, rolls
    finished days into the recency-weighted history, persists everything in a
    Store (`sentinel_plants_<entry_id>`) and backfills from the recorder.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store = Store(hass, STORAGE_VERSION, f"{DOMAIN}_plants_{entry_id}")
        self._loaded = False
        self._records: list[dict] = []
        self._days: dict[str, prof.DayAccumulator] = {}
        self._last: tuple[datetime, prof.Sample] | None = None
        self._last_save_ts: datetime | None = None
        self._cache: dict | None = None

    async def async_load(self) -> None:
        if self._loaded:
            return
        data = await self._store.async_load()
        if data:
            self._records = [
                r for r in data.get("records", [])
                if len(r.get("share", [])) == prof.SLOTS_PER_DAY
            ][-prof.MAX_DAYS:]
            for day, acc in (data.get("partial") or {}).items():
                try:
                    self._days[day] = prof.DayAccumulator(
                        day=day, load=acc["load"], pv=acc["pv"],
                        seen=acc["seen"], limited=acc["limited"],
                    )
                except (KeyError, TypeError):
                    continue
        self._loaded = True

    async def _async_save(self) -> None:
        await self._store.async_save({
            "records": self._records,
            "partial": {
                day: {
                    "load": [[round(v, 4) for v in p] for p in acc.load],
                    "pv": [[round(v, 4) for v in p] for p in acc.pv],
                    "seen": [round(v, 1) for v in acc.seen],
                    "limited": acc.limited,
                }
                for day, acc in self._days.items()
            },
        })

    async def async_record(self, now: datetime, sample: prof.Sample) -> None:
        """Hold the previous reading up to `now`, then roll any finished day."""
        if not self._loaded:
            return
        tz = now.tzinfo
        if self._last is not None:
            prev_t, prev_s = self._last
            if 0 < (now - prev_t).total_seconds() <= prof.MAX_GAP_SECONDS:
                prof._hold(self._days, prev_t, now, prev_s, tz)
        self._last = (now, sample)

        today = now.date().isoformat()
        finished = [d for d in self._days if d < today]
        for day in sorted(finished):
            rec = self._days.pop(day).finish()
            self._records = prof.add_record(self._records, rec)
            self._cache = None
            _LOGGER.debug(
                "PlantLearner rollover %s (%s)", day,
                "recorded" if rec else "skipped, too little observed",
            )
        if (
            finished
            or self._last_save_ts is None
            or (now - self._last_save_ts).total_seconds() >= SAVE_INTERVAL_SECONDS
        ):
            await self._async_save()
            self._last_save_ts = now

    async def async_backfill(
        self,
        hass: HomeAssistant,
        entities: dict[str, str],
        now: datetime,
        *,
        full_limit_kw: float,
        ceiling_kw: float,
    ) -> int:
        """Rebuild the day records from recorder history.

        `entities` maps role → entity_id for: load_1, load_2, pv_1, pv_2,
        soc_1, soc_2, limit_1, limit_2, export_1, export_2. Every state change
        updates the held value of its role; the readings are then integrated
        exactly as live. Returns the number of complete days written.
        """
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.history import (
            state_changes_during_period,
        )

        await self.async_load()
        start = dt_util.as_utc(now) - timedelta(days=prof.MAX_DAYS + 1)
        end = dt_util.as_utc(now)
        recorder = get_instance(hass)
        series: dict[str, list] = {}
        scales: dict[str, float] = {}
        for role, entity_id in entities.items():
            cur = hass.states.get(entity_id)
            unit = cur.attributes.get("unit_of_measurement") if cur else None
            scales[role] = 0.001 if unit == "W" else 1.0
            hist = await recorder.async_add_executor_job(
                state_changes_during_period, hass, start, end, entity_id,
            )
            series[role] = [
                (st.last_changed, st.state) for st in hist.get(entity_id, [])
            ]
        tz = dt_util.as_local(now).tzinfo

        def _work() -> list[dict]:
            stream = sorted(
                (t, role, value)
                for role, rows in series.items()
                for t, value in rows
            )
            held: dict[str, float | None] = {}
            events = []
            for t, role, value in stream:
                try:
                    held[role] = float(value) * scales[role]
                except (TypeError, ValueError):
                    held[role] = None
                events.append((t, _sample_from(held, full_limit_kw, ceiling_kw)))
            return prof.integrate(events, tz)

        records = await hass.async_add_executor_job(_work)
        today = dt_util.as_local(now).date().isoformat()
        records = [r for r in records if r["day"] < today][-prof.MAX_DAYS:]
        if not records:
            _LOGGER.warning("PlantLearner backfill found no complete days")
            return 0
        self._records = records
        self._days = {d: a for d, a in self._days.items() if d >= today}
        self._cache = None
        await self._async_save()
        _LOGGER.info("PlantLearner backfill wrote %d days", len(records))
        return len(records)

    # --------------------------------------------------------- read side ----

    def profiles(self) -> dict | None:
        """{'load': [plant1 48, plant2 48], 'share': 48 (plant 1's share)}, or
        None before any day is learned."""
        if not self._records:
            return None
        if self._cache is None:
            self._cache = {
                "load": [
                    prof.load_profile(self._records, 0),
                    prof.load_profile(self._records, 1),
                ],
                "share": prof.share_profile(self._records),
            }
        return self._cache

    @property
    def days(self) -> int:
        return len(self._records)


def _sample_from(
    held: dict[str, float | None], full_limit_kw: float, ceiling_kw: float,
) -> prof.Sample:
    """A two-plant reading from the latest value of each role."""
    limited = any(
        prof.is_limited(
            held.get(f"soc_{p}"), held.get(f"limit_{p}"), held.get(f"export_{p}"),
            full_limit_kw=full_limit_kw, ceiling_kw=ceiling_kw,
        )
        for p in (1, 2)
    )
    return prof.Sample(
        load=(held.get("load_1"), held.get("load_2")),
        pv=(held.get("pv_1"), held.get("pv_2")),
        limited=limited,
    )


def sample_from_values(
    held: dict[str, float | None], full_limit_kw: float, ceiling_kw: float,
) -> prof.Sample:
    """Public wrapper used by the coordinator for the live reading."""
    return _sample_from(held, full_limit_kw, ceiling_kw)
