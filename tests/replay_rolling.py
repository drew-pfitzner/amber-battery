"""Rolling replay with imperfect forecasts: old selling rules vs new.

Each plant is run on its own (no net metering) over real days, 5 minutes at a
time, on what really happened (its own load and solar, real prices). Every
15 minutes it re-plans the way Sentinel does, but the plan only knows:

- prices: the real ones from then on (a perfect price forecast, which flatters
  selling, so it is a fair test of whether the new rules give too much away);
- load and solar: that plant's mean for the half-hour over the previous 7 days
  (the learned-profile stand-in), with the live 5-min values for the first slot.

Policies:
- self:  plain Maximum Self Consumption, no planner.
- old:   sell when the plan says EXPORT and feed-in >= sell_min; a battery sale
         also needs the cautious plan to agree (live before 21 Dec).
- new:   any sale below a full pack also needs the lean "spare" plan to agree,
         and each action is held 15 min unless a hard stop.

Money is per plant: import x import price minus export x feed-in, plus the
energy left at the end valued at 20c. Requires tests/fixtures/stats5_2026-12.json.

Run: python3 tests/replay_rolling.py [first_day last_day]   (e.g. 18 21)
"""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import pathlib
import sys
from zoneinfo import ZoneInfo

_ROOT = pathlib.Path(__file__).parent.parent
_spec = importlib.util.spec_from_file_location(
    "planner", _ROOT / "custom_components/sentinel/planner.py")
P = importlib.util.module_from_spec(_spec)
sys.modules["planner"] = P
_spec.loader.exec_module(P)

TZ = ZoneInfo("Australia/Sydney")
FIXTURE = _ROOT / "tests/fixtures/stats5_2026-12.json"
LOAD = ("sensor.sigen_plant_consumed_power", "sensor.sigen_plant_2_consumed_power")
PV = ("sensor.sigen_plant_pv_power", "sensor.sigen_plant_2_pv_power")
SOC = ("sensor.sigen_plant_battery_state_of_charge", "sensor.sigen_plant_2_battery_state_of_charge")
IMP, EXP = "sensor.hill_end_general_price", "sensor.hill_end_feed_in_price"
CAP, STEP = 24.5, 300_000
REPLAN = 3            # 5-min steps between plans
HORIZON_H = 24
END_VALUE = 0.20
HOLD = 3              # 5-min steps = 15 min
FULL, HYST, STOP, SPIKE = 97.0, 0.02, 0.01, 0.30


def params():
    return P.Params(capacity_kwh=CAP, backup_kwh=2.45, export_floor_kwh=0.25 * CAP,
                    grid_max_kwh=0.9 * CAP, grid_charge_kw=7.5, batt_charge_kw=10.0,
                    batt_discharge_kw=12.0, export_kw=7.0, import_kw=12.0, step_pct=1.0)


def load():
    d = json.load(open(FIXTURE))
    return {e: {t: v for t, v in rows if v is not None} for e, rows in d.items()}


def val(d, e, t, last=0.0):
    v = d[e].get(t)
    return last if v is None else v


def profile(d, e, t, days=7):
    """Mean kW for t's half-hour over the previous `days` days."""
    vals = []
    base = t - t % 1_800_000
    for k in range(1, days + 1):
        for j in range(6):
            v = d[e].get(base - k * 86_400_000 + j * STEP)
            if v is not None:
                vals.append(v)
    return sum(vals) / len(vals) if vals else 0.0


def amber(d, e, t0, n):
    out, last = [], 0.0
    for k in range(n):
        t = t0 + k * STEP
        last = val(d, e, t, last)
        s = datetime.fromtimestamp(t / 1000, timezone.utc)
        out.append({"start_time": (s + timedelta(seconds=1)).isoformat(),
                    "end_time": (s + timedelta(minutes=5)).isoformat(), "duration": 5,
                    "per_kwh": last, "advanced_price_predicted": last,
                    "advanced_price_low": last, "advanced_price_high": last,
                    "descriptor": "neutral"})
    return out


def make_plans(d, k, t, soc):
    now = datetime.fromtimestamp(t / 1000, timezone.utc)
    n = HORIZON_H * 12
    general, feed_in = amber(d, IMP, t, n), amber(d, EXP, t, n)
    cache = {}

    def prof(e, when):
        key = (e, int(when.timestamp() * 1000))
        if key not in cache:
            cache[key] = profile(d, e, key[1])
        return cache[key]

    pl = P.PlantInputs(
        soc_pct=soc, params=params(),
        load_kwh_at=lambda w: prof(LOAD[k], w) * 0.5,
        pv_kw_at=lambda w: prof(PV[k], w),
        live_load_kw=val(d, LOAD[k], t), live_pv_kw=val(d, PV[k], t))
    return P.plan_plants(general, feed_in, now, [pl], live_import=val(d, IMP, t),
                         live_feed_in=val(d, EXP, t), evening_floor=True, tz=TZ)[0]


def step(e, load_kw, pv_kw, action, rate, p):
    """One 5-min step of a Sigen plant. Returns (new kWh, grid kWh + import)."""
    h = 5 / 60
    net = (load_kw - pv_kw) * h
    if action == P.ACTION_EXPORT:
        want = net + rate * h
    elif action == P.ACTION_CHARGE:
        want = net - rate * h
    else:
        want = net
    if want >= 0:
        take = min(want / p.eff_discharge, p.batt_discharge_kw * h, max(0.0, e - p.backup_kwh))
        e -= take
        g = net - take * p.eff_discharge
        if action == P.ACTION_EXPORT:
            g = max(g, -rate * h)
    else:
        put = min(-want * p.eff_charge, p.batt_charge_kw * h, p.capacity_kwh - e)
        e += put
        g = net + put / p.eff_charge
    return e, g


def decide(policy, pp, now, soc, feed, imp, held, since_steps, prev_rate, p):
    slot, cslot = pp.plan.slot_at(now), pp.cautious.slot_at(now)
    sslot = pp.spare.slot_at(now)
    floor = p.export_floor_kwh / CAP * 100
    act, rate = P.ACTION_SELF, 0.0
    if slot is None:
        return act, rate
    gate = slot.sell_min - (HYST if policy == "new" and held == P.ACTION_EXPORT else 0.0)
    if slot.action == P.ACTION_EXPORT and feed >= gate:
        draining = slot.soc_end < slot.soc_start
        if policy == "old":
            ok = not draining or (cslot and cslot.action == P.ACTION_EXPORT
                                  and soc > max(floor, slot.soc_end - 1.0))
        else:
            spare_ok = soc >= FULL or (sslot and sslot.action == P.ACTION_EXPORT)
            ok = spare_ok and (not draining or soc > max(floor, slot.soc_end - 1.0))
        if ok:
            h = (slot.end - slot.start).total_seconds() / 3600
            act = P.ACTION_EXPORT
            rate = max(1.0, min(p.export_kw, round(-slot.grid_kwh / h * 2) / 2))
    if act == P.ACTION_SELF and cslot and cslot.action == P.ACTION_CHARGE \
            and imp <= cslot.buy_max and soc < 90:
        h = (cslot.end - cslot.start).total_seconds() / 3600
        act = P.ACTION_CHARGE
        rate = max(1.0, min(p.grid_charge_kw, round((max(0, cslot.grid_kwh) / h + 0.5) * 2) / 2))
    if policy == "new" and act != held and since_steps < HOLD:
        if held == P.ACTION_SELF:
            hard = feed >= SPIKE
        elif held == P.ACTION_EXPORT:
            hard = feed < STOP or soc <= floor
        else:
            hard = soc >= 90
        if not hard:
            return held, prev_rate
    return act, rate


def run(d, k, t0, t1, policy):
    p = params()
    e = val(d, SOC[k], t0) / 100 * CAP
    money = imp_kwh = exp_kwh = 0.0
    changes, held, since, rate, pp = 0, P.ACTION_SELF, 99, 0.0, None
    sold_cheap = 0.0
    t, i = t0, 0
    while t < t1:
        ld, pv = val(d, LOAD[k], t), val(d, PV[k], t)
        buy, feed = val(d, IMP, t), val(d, EXP, t)
        soc = e / CAP * 100
        if policy == "self":
            act, r = P.ACTION_SELF, 0.0
        else:
            if i % REPLAN == 0:
                pp = make_plans(d, k, t, soc)
            now = datetime.fromtimestamp(t / 1000, timezone.utc)
            act, r = decide(policy, pp, now, soc, feed, buy, held, since, rate, p)
        if act != held:
            changes += 1
            held, since = act, 0
        else:
            since += 1
        rate = r
        e2, g = step(e, ld, pv, act, r, p)
        if policy == "self" and g < 0 and feed < 0.01:
            g = 0.0                                   # Solar Curtail
        if g > 0:
            money -= g * buy
            imp_kwh += g
        else:
            money += -g * max(0.0, feed)
            exp_kwh += -g
            if e2 < e and act == P.ACTION_EXPORT and feed < 0.15:
                sold_cheap += min(-g, (e - e2))
        e = e2
        t += STEP
        i += 1
    money += (e - val(d, SOC[k], t0) / 100 * CAP) * END_VALUE
    return {"money": money, "imp": imp_kwh, "exp": exp_kwh, "changes": changes,
            "end_soc": e / CAP * 100, "sold_cheap": sold_cheap}


def main():
    d = load()
    a, b = (int(x) for x in sys.argv[1:3]) if len(sys.argv) > 2 else (18, 21)
    print("Per plant, whole days from 00:00 (money = paid to you; + end-energy change at 20c)")
    print(f"{'day':7}{'pl':>3} | {'self $':>7} | {'old $':>7} {'chg':>4} {'cheap':>5} | "
          f"{'new $':>7} {'chg':>4} {'cheap':>5} | imp self/old/new kWh")
    tot = {"self": 0.0, "old": 0.0, "new": 0.0}
    for day in range(a, b + 1):
        start = datetime(2026, 12, day, tzinfo=TZ)
        t0 = int(start.timestamp() * 1000)
        t1 = int((start + timedelta(days=1)).timestamp() * 1000)
        if d[IMP].get(t1 - STEP) is None:
            t1 = max(d[IMP]) + STEP                    # today: up to now
        for k in (0, 1):
            r = {pol: run(d, k, t0, t1, pol) for pol in ("self", "old", "new")}
            for pol in tot:
                tot[pol] += r[pol]["money"]
            print(f"{start:%a %d}{k + 1:>3} | {r['self']['money']:7.2f} | "
                  f"{r['old']['money']:7.2f} {r['old']['changes']:4d} {r['old']['sold_cheap']:5.1f} | "
                  f"{r['new']['money']:7.2f} {r['new']['changes']:4d} {r['new']['sold_cheap']:5.1f} | "
                  f"{r['self']['imp']:.1f}/{r['old']['imp']:.1f}/{r['new']['imp']:.1f}")
    print(f"TOTAL  self ${tot['self']:.2f}   old ${tot['old']:.2f}   new ${tot['new']:.2f}")
    print("chg = action changes; cheap = kWh of battery sold under 15c")


if __name__ == "__main__":
    main()
