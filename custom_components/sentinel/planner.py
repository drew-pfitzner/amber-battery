"""Forecast planner for Sentinel.

Works out, half-hour by half-hour over the Amber forecast horizon, whether the
pack should **charge from the grid**, run on plain **self-consumption**, or
**export** to the grid, so that money in minus money out is as large as
possible. Every kWh goes to its best use: sold at the best feed-in price still
ahead, or kept to avoid buying at a dear import price later.

Pure Python (no Home Assistant imports) so it can be tested offline. The
coordinator gathers the inputs, calls `build_slots` then `solve` in an executor,
and acts on the slot covering *now*.

How it decides — a step-by-step search over (half-hour, stored kWh):

- State: stored energy, in 1 % steps of the combined pack.
- Each half-hour, any reachable next level may be picked. The energy balance
  `load − pv + battery draw` gives the grid flow; import costs the import
  price, export earns the feed-in price (never below zero: SOLAR_CURTAIL blocks
  export at a negative price), every kWh taken out of the pack pays a small
  wear cost.
- Limits: the ESS backup reserve is the floor for ordinary use; energy may only
  be *exported* from the pack while staying above the export floor (min reserve,
  and the learned evening load still ahead when the evening floor is on); grid
  charging stops at the max-charge SOC (solar may fill to 100 %); grid import
  while charging is capped at the grid-charge rate; battery export is capped at
  the export ceiling.
- Whatever is left at the end of the horizon is valued at what it would save
  on the last few half-hours' import, so the plan doesn't dump the pack just
  because the forecast runs out.

Each planned half-hour is then labelled against what plain self-consumption
would have done from the same start: higher → CHARGE, lower → EXPORT, same →
SELF. Each slot also carries the live-price gates the coordinator applies:
`sell_min` (sell only if live feed-in is at least this) and `buy_max` (buy only
if live import is at most this), both read off the value of one more stored kWh
at the end of that slot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import math

SLOT_MINUTES = 30
SLOT_HOURS = SLOT_MINUTES / 60.0

ACTION_CHARGE = "CHARGE"
ACTION_EXPORT = "EXPORT"
ACTION_SELF = "SELF"

_EPS = 1e-6
_INF = float("inf")


@dataclass
class Slot:
    """One planning step (normally a half-hour; the first is the part left)."""

    start: datetime
    end: datetime
    imp: float              # import $/kWh (predicted)
    exp: float              # feed-in $/kWh (predicted)
    exp_low: float          # feed-in $/kWh, low band (for the cautious plan)
    descriptor: str = ""
    pv_kwh: float = 0.0
    load_kwh: float = 0.0
    floor_kwh: float = 0.0  # battery export may not leave less than this stored

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600.0


@dataclass
class Params:
    """Plant limits and money settings, all in kWh / kW / $."""

    capacity_kwh: float = 49.0
    backup_kwh: float = 4.9        # ESS backup reserve — pack won't go below
    export_floor_kwh: float = 12.25  # min reserve — exports stop here
    grid_max_kwh: float = 44.1     # grid charging stops here (max-charge SOC)
    grid_charge_kw: float = 15.0   # total grid import allowed while charging
    batt_charge_kw: float = 20.0   # most the packs will take
    batt_discharge_kw: float = 24.0
    export_kw: float = 14.0        # export ceiling (both plants)
    import_kw: float = 24.0
    eff_charge: float = 0.95
    eff_discharge: float = 0.95
    wear: float = 0.03             # $ per kWh taken out of the pack
    step_pct: float = 0.5          # state resolution, % of pack
    terminal_slots: int = 4        # half-hours averaged for end-of-plan value
    act_margin: float = 0.01       # $ a slot's action must beat self-consumption by


@dataclass
class PlanSlot:
    start: datetime
    end: datetime
    action: str
    soc_start: float       # % of pack
    soc_end: float
    soc_self: float        # where plain self-consumption would have ended
    grid_kwh: float        # + import / − export
    cost: float            # $ (+ paid, − earned)
    imp: float
    exp: float
    sell_min: float        # live feed-in must reach this to export
    buy_max: float         # live import must be at or under this to charge
    pv_kwh: float
    load_kwh: float


@dataclass
class Plan:
    created: datetime
    slots: list[PlanSlot] = field(default_factory=list)
    cost: float = 0.0           # $ over the horizon, plan (end value included)
    baseline_cost: float = 0.0  # $ over the horizon, plain self-consumption
    end_value: float = 0.0      # $ per kWh credited for energy left at the end

    @property
    def gain(self) -> float:
        """$ the plan makes over plain self-consumption."""
        return self.baseline_cost - self.cost

    def slot_at(self, when: datetime) -> PlanSlot | None:
        for s in self.slots:
            if s.start <= when < s.end:
                return s
        return None


# ---------------------------------------------------------------- inputs ----

def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _price(iv: dict, now: datetime, band: str) -> float:
    """Price for one Amber interval. Past/current intervals: the actual
    `per_kwh`. Forecast intervals: Amber's advanced price (better than the raw
    AEMO-based `per_kwh`), `band` = predicted / low / high."""
    start = _parse(iv["start_time"])
    if start <= now:
        return float(iv["per_kwh"])
    value = iv.get(f"advanced_price_{band}")
    if value is None:
        value = iv.get("advanced_price_predicted")
    return float(value if value is not None else iv["per_kwh"])


def _bucket(end: datetime) -> datetime:
    """Start of the half-hour an interval belongs to, keyed off its end time
    (Amber intervals run e.g. 20:45:01 → 20:50:00)."""
    t = end - timedelta(seconds=1)
    return t.replace(minute=(t.minute // SLOT_MINUTES) * SLOT_MINUTES,
                     second=0, microsecond=0)


def build_slots(
    general: list[dict],
    feed_in: list[dict],
    now: datetime,
    *,
    pv_kw_at,            # callable(datetime slot_start) -> avg kW forecast or None
    load_kwh_at,         # callable(datetime slot_start) -> kWh per half-hour
    live_pv_kw: float | None = None,
    live_load_kw: float | None = None,
    live_import: float | None = None,
    live_feed_in: float | None = None,
) -> list[Slot]:
    """Turn the two Amber forecast lists into half-hour slots from `now`.

    5-minute intervals are averaged into their half-hour (weighted by
    duration). The first slot is trimmed to start at `now`, and uses the live
    PV, load and prices instead of the forecasts: forecasts are poor that close
    in, and a spike that has actually arrived must be sold into now.
    """
    now = now.astimezone(timezone.utc)

    def collect(items: list[dict], band: str) -> dict[datetime, tuple[float, float]]:
        acc: dict[datetime, list[float]] = {}
        for iv in items:
            end = _parse(iv["end_time"]).astimezone(timezone.utc)
            if end <= now:
                continue
            key = _bucket(end)
            minutes = float(iv.get("duration") or SLOT_MINUTES)
            row = acc.setdefault(key, [0.0, 0.0])
            row[0] += _price(iv, now, band) * minutes
            row[1] += minutes
        return {k: (v[0] / v[1], v[1]) for k, v in acc.items() if v[1] > 0}

    imp = collect(general, "predicted")
    exp = collect(feed_in, "predicted")
    exp_low = collect(feed_in, "low")
    desc: dict[datetime, str] = {}
    for iv in general:
        end = _parse(iv["end_time"]).astimezone(timezone.utc)
        if end > now:
            desc[_bucket(end)] = iv.get("descriptor") or ""

    slots: list[Slot] = []
    for key in sorted(k for k in imp if k in exp):
        # The first slot always starts at `now`: Amber's forecast begins at
        # the *next* 5-minute interval, so without this the minutes until
        # then belong to no slot and there is no action for "now".
        start = now if not slots else key
        end = key + timedelta(minutes=SLOT_MINUTES)
        if end <= start:
            continue
        if slots and slots[-1].end != start:
            break  # stop at the first hole in the forecast
        s = Slot(
            start=start, end=end, imp=imp[key][0], exp=exp[key][0],
            exp_low=exp_low.get(key, exp[key])[0], descriptor=desc.get(key, ""),
        )
        if not slots:
            if live_import is not None:
                s.imp = live_import
            if live_feed_in is not None:
                s.exp = s.exp_low = live_feed_in
        frac = s.hours / SLOT_HOURS
        pv_kw = pv_kw_at(key)
        load = load_kwh_at(key)
        if not slots and live_pv_kw is not None:
            s.pv_kwh = max(0.0, live_pv_kw) * s.hours
        else:
            s.pv_kwh = max(0.0, pv_kw or 0.0) * s.hours
        if not slots and live_load_kw is not None:
            s.load_kwh = max(0.0, live_load_kw) * s.hours
        else:
            s.load_kwh = max(0.0, load) * frac
        slots.append(s)
    return slots


def apply_evening_floor(
    slots: list[Slot],
    *,
    reserve_kwh: float,
    load_kwh_at,
    tz,
    floor_from_hour: int = 12,
    evening_start_hour: int = 16,
    evening_end_hour: int = 22,
) -> None:
    """Hard evening cover: from `floor_from_hour` until the evening ends, never
    export from the pack below the reserve plus the learned load still ahead
    in the evening window. Mornings are left alone (the sun refills the pack)."""
    for s in slots:
        local_end = s.end.astimezone(tz)
        if not (floor_from_hour <= s.start.astimezone(tz).hour < evening_end_hour):
            continue
        day = local_end.replace(hour=0, minute=0, second=0, microsecond=0)
        ev_start = day.replace(hour=evening_start_hour)
        ev_end = day.replace(hour=evening_end_hour)
        t = max(local_end, ev_start)
        need = 0.0
        while t < ev_end:
            need += load_kwh_at(t.astimezone(timezone.utc))
            t += timedelta(minutes=SLOT_MINUTES)
        s.floor_kwh = max(s.floor_kwh, reserve_kwh + need)


# ---------------------------------------------------------------- solver ----

def _self_step(cur: float, s: Slot, p: Params, lo: float, hi: float) -> float:
    """Stored kWh at the end of `s` under plain self-consumption."""
    surplus = s.pv_kwh - s.load_kwh
    if surplus >= 0:
        add = min(surplus * p.eff_charge, p.batt_charge_kw * s.hours)
        return min(hi, cur + add)
    take = min(-surplus / p.eff_discharge, p.batt_discharge_kw * s.hours)
    return max(lo, min(cur, cur - take))


def _step_cost(cur: float, nxt: float, s: Slot, p: Params, exp_price: float) -> float:
    """$ for moving the pack from `cur` to `nxt` kWh over slot `s`, or inf."""
    h = s.hours
    d = nxt - cur
    if d > p.batt_charge_kw * h + _EPS or -d > p.batt_discharge_kw * h + _EPS:
        return _INF
    bus = d / p.eff_charge if d >= 0 else d * p.eff_discharge
    net = s.load_kwh - s.pv_kwh + bus  # + import, − export
    cost = p.wear * max(0.0, -d)
    if net > _EPS:
        if d > _EPS:
            # Charging while importing: grid is feeding the pack.
            if nxt > p.grid_max_kwh + _EPS:
                return _INF
            if net > p.grid_charge_kw * h + _EPS:
                return _INF
        elif net > p.import_kw * h + _EPS:
            return _INF
        return cost + net * s.imp
    export = -net
    batt_export = 0.0 if d >= 0 else min(export, -bus)
    if batt_export > _EPS:
        if batt_export > p.export_kw * h + _EPS:
            return _INF
        if nxt < max(p.export_floor_kwh, s.floor_kwh) - _EPS:
            return _INF
    paid = min(export, p.export_kw * h)  # PV beyond the ceiling is curtailed
    return cost - paid * max(0.0, exp_price)


def _interp(values: list[float], x: float, lo: int, hi: int) -> float:
    """values[] read at fractional index x (clamped to [lo, hi])."""
    x = min(float(hi), max(float(lo), x))
    a = int(math.floor(x))
    b = min(hi, a + 1)
    f = x - a
    va, vb = values[a], values[b]
    if va == _INF or vb == _INF:
        return values[int(round(x))]
    return va * (1.0 - f) + vb * f


def solve(slots: list[Slot], soc_pct: float, p: Params, *, cautious: bool = False,
          now: datetime | None = None) -> Plan:
    """Best plan from `soc_pct` over `slots`. `cautious` prices feed-in at the
    low band — used to decide grid buying, so we never buy for a spike that may
    not come."""
    created = now or (slots[0].start if slots else datetime.now(timezone.utc))
    plan = Plan(created=created)
    if not slots:
        return plan

    step = p.capacity_kwh * p.step_pct / 100.0
    n_states = int(round(100.0 / p.step_pct))
    lo_i = max(0, int(math.ceil(p.backup_kwh / step - _EPS)))
    hi_i = n_states
    cur_kwh = min(p.capacity_kwh, max(0.0, soc_pct / 100.0 * p.capacity_kwh))
    start_i = min(hi_i, max(lo_i, int(round(cur_kwh / step))))

    tail = slots[-p.terminal_slots:]
    end_value = max(0.0, sum(s.imp for s in tail) / len(tail) * p.eff_discharge - p.wear)
    plan.end_value = end_value

    n = len(slots)
    prices = [s.exp_low if cautious else s.exp for s in slots]
    # value[t][i]: least $ from slot t onward, holding i steps at its start.
    value = [[_INF] * (hi_i + 1) for _ in range(n + 1)]
    choice = [[-1] * (hi_i + 1) for _ in range(n)]
    for i in range(lo_i, hi_i + 1):
        value[n][i] = -i * step * end_value

    for t in range(n - 1, -1, -1):
        s = slots[t]
        up = int(p.batt_charge_kw * s.hours / step) + 1
        down = int(p.batt_discharge_kw * s.hours / step) + 1
        vt, vn, ct = value[t], value[t + 1], choice[t]
        for i in range(lo_i, hi_i + 1):
            cur = i * step
            # Plain self-consumption is the default; anything else must beat
            # it by ACT_MARGIN, so the plan never switches modes for pennies.
            # It is scored at its exact end level (value read between grid
            # states), so rounding onto the grid never makes it look worse.
            self_end = _self_step(cur, s, p, lo_i * step, hi_i * step)
            self_j = min(hi_i, max(lo_i, int(round(self_end / step))))
            best, best_j = _INF, -1
            c = _step_cost(cur, self_end, s, p, prices[t])
            v_self = _interp(vn, self_end / step, lo_i, hi_i)
            if c != _INF and v_self != _INF:
                best, best_j = c + v_self, self_j
            for j in range(max(lo_i, i - down), min(hi_i, i + up) + 1):
                if j == self_j:
                    continue
                tail_v = vn[j]
                if tail_v == _INF:
                    continue
                c = _step_cost(cur, j * step, s, p, prices[t])
                if c == _INF:
                    continue
                total = c + tail_v
                if total < best - (p.act_margin if best_j == self_j else 1e-9):
                    best, best_j = total, j
            if best_j < 0:
                # Nothing feasible (e.g. load beyond import cap): fall back to
                # self-consumption so the plan always exists.
                nxt = _self_step(cur, s, p, lo_i * step, hi_i * step)
                best_j = min(hi_i, max(lo_i, int(round(nxt / step))))
                best = _step_cost(cur, best_j * step, s, p, prices[t])
                best = (best if best != _INF else 0.0) + vn[best_j]
            vt[i], ct[i] = best, best_j

    plan.cost = value[0][start_i]

    # Walk the chosen path, labelling each slot against self-consumption.
    i = start_i
    for t, s in enumerate(slots):
        j = choice[t][i]
        cur, nxt = i * step, j * step
        self_end = _self_step(cur, s, p, lo_i * step, hi_i * step)
        # A full step either side, so rounding to the state grid alone never
        # reads as an action.
        if nxt > self_end + step + _EPS:
            action = ACTION_CHARGE
        elif nxt < self_end - step - _EPS:
            action = ACTION_EXPORT
        else:
            action = ACTION_SELF
        d = nxt - cur
        bus = d / p.eff_charge if d >= 0 else d * p.eff_discharge
        grid = s.load_kwh - s.pv_kwh + bus
        if grid < 0:
            grid = -min(-grid, p.export_kw * s.hours)
        # Value of one more stored kWh at the end of this slot (central diff).
        vn = value[t + 1]
        a, b = max(lo_i, j - 1), min(hi_i, j + 1)
        if b > a and vn[a] != _INF and vn[b] != _INF:
            keep = (vn[a] - vn[b]) / ((b - a) * step)
        else:
            keep = end_value
        buy_max = keep * p.eff_charge
        if nxt < cur - _EPS:
            # Pack is giving energy up: a kWh sold must beat keeping it.
            sell_min = (keep + p.wear) / p.eff_discharge
        else:
            # Only solar is being sold: it must beat storing that solar.
            sell_min = buy_max
        plan.slots.append(PlanSlot(
            start=s.start, end=s.end, action=action,
            soc_start=round(cur / p.capacity_kwh * 100, 1),
            soc_end=round(nxt / p.capacity_kwh * 100, 1),
            soc_self=round(self_end / p.capacity_kwh * 100, 1),
            grid_kwh=round(grid, 3),
            cost=round(_step_cost(cur, nxt, s, p, prices[t]), 4),
            imp=round(s.imp, 4), exp=round(prices[t], 4),
            sell_min=round(sell_min, 4), buy_max=round(buy_max, 4),
            pv_kwh=round(s.pv_kwh, 3), load_kwh=round(s.load_kwh, 3),
        ))
        i = j

    plan.baseline_cost = baseline_cost(slots, soc_pct, p, prices, end_value)
    return plan


def baseline_cost(slots: list[Slot], soc_pct: float, p: Params,
                  prices: list[float], end_value: float) -> float:
    """$ over the horizon running plain self-consumption, same end credit."""
    lo, hi = p.backup_kwh, p.capacity_kwh
    cur = min(hi, max(lo, soc_pct / 100.0 * p.capacity_kwh))
    total = 0.0
    for s, price in zip(slots, prices):
        nxt = _self_step(cur, s, p, lo, hi)
        d = nxt - cur
        bus = d / p.eff_charge if d >= 0 else d * p.eff_discharge
        net = s.load_kwh - s.pv_kwh + bus
        total += p.wear * max(0.0, -d)
        if net > 0:
            total += net * s.imp
        else:
            total -= min(-net, p.export_kw * s.hours) * max(0.0, price)
        cur = nxt
    return total - cur * end_value


# ------------------------------------------------------------ per plant ----

@dataclass
class PlantInputs:
    """One plant + phase as its own system (no net metering): its own pack,
    SOC, load, share of the site's solar and limits. Prices are shared."""

    soc_pct: float
    params: Params
    load_kwh_at: object          # callable(UTC slot start) -> kWh per half-hour
    pv_kw_at: object             # callable(UTC slot start) -> avg kW or None
    live_pv_kw: float | None = None
    live_load_kw: float | None = None


@dataclass
class PlantPlan:
    plan: Plan                   # predicted feed-in — used for exports
    cautious: Plan               # low-band feed-in — used for grid buying
    spare: Plan | None = None    # lean day (more load, less sun) — may we sell?


# The "spare" plan asks: if tonight's load runs high and tomorrow's sun runs low,
# would selling now still pay? A kWh sold that is then bought back costs the
# import price (20-30c) but earned only the feed-in (5-15c), so a sale must
# survive a bad guess. Seen 17-21 Dec: plant 1 sold at 8-12c (solar at midday,
# battery at night) yet never reached full, and bought it back at 20-30c.
SPARE_LOAD_FACTOR = 1.25         # night load per plant swings -50..+118 %
SPARE_PV_FACTOR = 0.85           # Solcast reads ~8 % high, plus the share error


def lean_slots(slots: list[Slot], load_factor: float = SPARE_LOAD_FACTOR,
               pv_factor: float = SPARE_PV_FACTOR) -> list[Slot]:
    """The same slots on a worse day: load scaled up, solar scaled down."""
    out = []
    for s in slots:
        c = Slot(start=s.start, end=s.end, imp=s.imp, exp=s.exp, exp_low=s.exp_low,
                 descriptor=s.descriptor, pv_kwh=s.pv_kwh * pv_factor,
                 load_kwh=s.load_kwh * load_factor, floor_kwh=s.floor_kwh)
        out.append(c)
    return out


def plan_plants(
    general: list[dict],
    feed_in: list[dict],
    now: datetime,
    plants: list[PlantInputs],
    *,
    live_import: float | None = None,
    live_feed_in: float | None = None,
    evening_floor: bool = True,
    tz=None,
    floor_from_hour: int = 12,
    evening_start_hour: int = 16,
    evening_end_hour: int = 22,
) -> list[PlantPlan]:
    """A predicted and a cautious plan for each plant, from shared prices.

    Each plant's slots carry only its own load and its own solar, so a plant
    can never plan on energy that is sitting in the other pack. The evening
    floor (when on) is that plant's reserve plus *its own* evening load ahead.
    """
    out = []
    for pl in plants:
        slots = build_slots(
            general, feed_in, now,
            pv_kw_at=pl.pv_kw_at, load_kwh_at=pl.load_kwh_at,
            live_pv_kw=pl.live_pv_kw, live_load_kw=pl.live_load_kw,
            live_import=live_import, live_feed_in=live_feed_in,
        )
        if evening_floor and tz is not None:
            apply_evening_floor(
                slots, reserve_kwh=pl.params.export_floor_kwh,
                load_kwh_at=pl.load_kwh_at, tz=tz,
                floor_from_hour=floor_from_hour,
                evening_start_hour=evening_start_hour,
                evening_end_hour=evening_end_hour,
            )
        out.append(PlantPlan(
            plan=solve(slots, pl.soc_pct, pl.params, now=now),
            cautious=solve(slots, pl.soc_pct, pl.params, cautious=True, now=now),
            spare=solve(lean_slots(slots), pl.soc_pct, pl.params, cautious=True, now=now),
        ))
    return out
