"""Replay of 15–17 Dec 2026: pooled planner vs per-plant planner.

What happened on 16→17 Dec: the pooled plan treated both packs as one 49 kWh
pack and exported evenly from both in the evening. Plant 1 (≈2× plant 2's
evening/overnight load) hit its 10 % floor at 01:30 and bought ~7 kWh, while
plant 2 still held ~32 %. Without net metering that purchase is never
cancelled by plant 2's energy.

Each case starts at 16:00 with the real SOCs, real prices (as a perfect
forecast) and the real per-plant load and PV. Both planners are then
*executed per plant* with one dispatch model, the way the Sigens would carry
them out, and the overnight (22:00–07:00) import is compared with what each
plan expected and with what really happened (recorded per-plant grid flow;
that also carries the live forecast's errors, so it's context, not a score). Requires tests/fixtures/stats5_2026-12.json (gitignored).

Run: python3 tests/test_phase_replay.py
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
E = {
    "load": ("sensor.sigen_plant_consumed_power", "sensor.sigen_plant_2_consumed_power"),
    "pv": ("sensor.sigen_plant_pv_power", "sensor.sigen_plant_2_pv_power"),
    "soc": ("sensor.sigen_plant_battery_state_of_charge",
            "sensor.sigen_plant_2_battery_state_of_charge"),
    "grid": ("sensor.sigen_plant_grid_active_power", "sensor.sigen_plant_2_grid_active_power"),
    "imp": "sensor.hill_end_general_price",
    "exp": "sensor.hill_end_feed_in_price",
}
BACKUP_PCT, MIN_RESERVE_PCT, MAX_SOC_PCT = 10.0, 25.0, 90.0


def load_fixture():
    d = json.load(open(FIXTURE))
    return {e: {t: v for t, v in rows if v is not None} for e, rows in d.items()}


def series(d, entity, start, hours):
    """5-minute means from `start` for `hours`, as a list (gaps held)."""
    out, last = [], 0.0
    t0 = int(start.timestamp() * 1000)
    for k in range(hours * 12):
        v = d[entity].get(t0 + k * 300_000)
        last = v if v is not None else last
        out.append(last)
    return out


def amber(prices, start):
    return [{
        "start_time": (start + timedelta(minutes=5 * k, seconds=1)).isoformat(),
        "end_time": (start + timedelta(minutes=5 * (k + 1))).isoformat(),
        "duration": 5, "per_kwh": p, "advanced_price_predicted": p,
        "advanced_price_low": p, "advanced_price_high": p, "descriptor": "neutral",
    } for k, p in enumerate(prices)]


def half_hour_fn(values_kw, start, kwh=False):
    """callable(UTC slot start) → mean kW (or kWh per half-hour) of that slot."""
    def at(t):
        k = int((t - start).total_seconds() // 300)
        k -= k % 6
        chunk = values_kw[k:k + 6] if 0 <= k < len(values_kw) else [0.0]
        avg = sum(chunk) / len(chunk) if chunk else 0.0
        return avg * 0.5 if kwh else avg
    return at


def plant_params(export_kw=7.0, charge_kw=7.5):
    cap = 24.5
    return P.Params(
        capacity_kwh=cap, backup_kwh=BACKUP_PCT / 100 * cap,
        export_floor_kwh=MIN_RESERVE_PCT / 100 * cap, grid_max_kwh=MAX_SOC_PCT / 100 * cap,
        grid_charge_kw=charge_kw, batt_charge_kw=10.0, batt_discharge_kw=12.0,
        export_kw=export_kw, import_kw=12.0, step_pct=1.0)


def pooled_params():
    cap = 49.0
    return P.Params(
        capacity_kwh=cap, backup_kwh=BACKUP_PCT / 100 * cap,
        export_floor_kwh=MIN_RESERVE_PCT / 100 * cap, grid_max_kwh=MAX_SOC_PCT / 100 * cap,
        grid_charge_kw=15.0, batt_charge_kw=20.0, batt_discharge_kw=24.0,
        export_kw=14.0, import_kw=24.0)


def dispatch(slots, actions, soc_pct, p):
    """Carry out per-slot (action, grid kW target) on one plant's own load/PV.
    SELF: Maximum Self Consumption. EXPORT: discharge to cover load + export
    at the target, down to the backup reserve. CHARGE: import at the target.
    Returns per-slot grid kWh (+ import / − export) and the final kWh."""
    e = soc_pct / 100 * p.capacity_kwh
    grid = []
    for s, (action, kw) in zip(slots, actions):
        h = s.hours
        net = s.load_kwh - s.pv_kwh                       # what the house needs
        if action == P.ACTION_EXPORT:
            want = net + kw * h                           # battery must supply this
        elif action == P.ACTION_CHARGE:
            want = net - kw * h
        else:
            want = net
        if want >= 0:
            take = min(want / p.eff_discharge, p.batt_discharge_kw * h,
                       max(0.0, e - p.backup_kwh))
            e -= take
            g = net - take * p.eff_discharge
            if action == P.ACTION_EXPORT:
                g = max(g, -kw * h)
        else:
            put = min(-want * p.eff_charge, p.batt_charge_kw * h, p.capacity_kwh - e)
            e += put
            g = net + put / p.eff_charge
        grid.append(g)
    return grid, e


def actions_of(plan, share=1.0):
    out = []
    for s in plan.slots:
        h = (s.end - s.start).total_seconds() / 3600
        out.append((s.action, abs(s.grid_kwh) / h * share))
    return out


def overnight(slots, values, day):
    a = datetime(day.year, day.month, day.day, 22, tzinfo=TZ)
    b = a + timedelta(hours=9)
    return sum(max(0.0, v) for s, v in zip(slots, values) if a <= s.start < b)


def money(slots, grid, end_kwh, end_value):
    cost = sum(g * s.imp if g > 0 else g * max(0.0, s.exp) for s, g in zip(slots, grid))
    return cost - end_kwh * end_value


def run_case(d, day):
    start = datetime(day.year, day.month, day.day, 16, tzinfo=TZ).astimezone(timezone.utc)
    hours = 29                                           # 16:00 → 21:00 next day (Amber runs 20–36 h)
    imp = series(d, E["imp"], start, hours)
    exp = series(d, E["exp"], start, hours)
    general, feed_in = amber(imp, start), amber(exp, start)
    load = [series(d, e, start, hours) for e in E["load"]]
    pv = [series(d, e, start, hours) for e in E["pv"]]
    soc = [d[e][int(start.timestamp() * 1000)] for e in E["soc"]]

    plants = [P.PlantInputs(soc_pct=soc[k], params=plant_params(),
                            load_kwh_at=half_hour_fn(load[k], start, kwh=True),
                            pv_kw_at=half_hour_fn(pv[k], start)) for k in (0, 1)]
    per = P.plan_plants(general, feed_in, start, plants, evening_floor=True, tz=TZ)

    pooled_slots = P.build_slots(
        general, feed_in, start,
        pv_kw_at=half_hour_fn([a + b for a, b in zip(*pv)], start),
        load_kwh_at=half_hour_fn([a + b for a, b in zip(*load)], start, kwh=True))
    P.apply_evening_floor(pooled_slots, reserve_kwh=pooled_params().export_floor_kwh,
                          load_kwh_at=half_hour_fn([a + b for a, b in zip(*load)], start, kwh=True),
                          tz=TZ)
    pooled = P.solve(pooled_slots, (soc[0] + soc[1]) / 2, pooled_params())

    res = {"soc": soc, "pooled_planned_night": overnight(
        pooled_slots, [s.grid_kwh for s in pooled.slots], day)}
    for name, acts in (("pooled", [actions_of(pooled, 0.5)] * 2),
                       ("per_plant", [actions_of(pp.plan) for pp in per])):
        out = []
        for k in (0, 1):
            slots = P.build_slots(general, feed_in, start,
                                  pv_kw_at=plants[k].pv_kw_at,
                                  load_kwh_at=plants[k].load_kwh_at)
            grid, end = dispatch(slots, acts[k], soc[k], plants[k].params)
            ev = per[k].plan.end_value
            out.append({"night": overnight(slots, grid, day),
                        "export": -sum(g for g in grid if g < 0),
                        "money": money(slots, grid, end, ev), "end_kwh": end})
        res[name] = out
    res["per_planned_night"] = [
        overnight(P.build_slots(general, feed_in, start, pv_kw_at=plants[k].pv_kw_at,
                                load_kwh_at=plants[k].load_kwh_at),
                  [s.grid_kwh for s in per[k].plan.slots], day) for k in (0, 1)]
    res["per_plans"] = per
    # What really happened (live pooled planner, exports on), per plant.
    real = []
    for k in (0, 1):
        slots = P.build_slots(general, feed_in, start, pv_kw_at=plants[k].pv_kw_at,
                              load_kwh_at=plants[k].load_kwh_at)
        g = half_hour_fn(series(d, E["grid"][k], start, hours), start, kwh=True)
        grid = [g(s.start) for s in slots]
        end_soc = series(d, E["soc"][k], start, hours)[-1]
        real.append({"night": overnight(slots, grid, day),
                     "money": money(slots, grid, end_soc / 100 * 24.5, per[k].plan.end_value)})
    res["real"] = real
    return res


def report(day, r):
    print(f"\n  {day:%d %b} 16:00, SOC {r['soc'][0]:.0f}/{r['soc'][1]:.0f}%")
    print(f"    pooled plan expects {r['pooled_planned_night']:.1f} kWh overnight import;"
          f" carried out per plant: {r['pooled'][0]['night']:.1f} + "
          f"{r['pooled'][1]['night']:.1f} kWh, net ${sum(x['money'] for x in r['pooled']):.2f}")
    print(f"    per-plant plans expect {r['per_planned_night'][0]:.1f} + "
          f"{r['per_planned_night'][1]:.1f} kWh; carried out: "
          f"{r['per_plant'][0]['night']:.1f} + {r['per_plant'][1]['night']:.1f} kWh, "
          f"net ${sum(x['money'] for x in r['per_plant']):.2f}")
    print(f"    evening/overnight export  pooled {r['pooled'][0]['export']:.1f}/"
          f"{r['pooled'][1]['export']:.1f}  per-plant {r['per_plant'][0]['export']:.1f}/"
          f"{r['per_plant'][1]['export']:.1f} kWh")
    print(f"    what really happened: {r['real'][0]['night']:.1f} + "
          f"{r['real'][1]['night']:.1f} kWh overnight, net ${sum(x['money'] for x in r['real']):.2f}")


def test_replay_15_to_17_dec():
    if not FIXTURE.exists():
        print("skip (no fixture)", end=" ")
        return
    d = load_fixture()
    for day in (datetime(2026, 12, 15), datetime(2026, 12, 16)):
        r = run_case(d, day)
        report(day, r)
        for k in (0, 1):
            # No pack imports overnight more than its own plan said it would:
            # it never counted on the other pack's energy.
            unplanned = r["per_plant"][k]["night"] - r["per_planned_night"][k]
            assert unplanned < 0.3, (day, k, unplanned)
            assert r["per_planned_night"][k] < 1.0, (day, k, r["per_planned_night"][k])
        # Per-plant planning is never worse in real (unnetted) money.
        per_money = sum(x["money"] for x in r["per_plant"])
        pooled_money = sum(x["money"] for x in r["pooled"])
        assert per_money <= pooled_money + 0.05, (day, per_money, pooled_money)
        if day.day == 16:
            # The real failure: plant 1 really bought ~7 kWh overnight that the
            # pooled plan expected plant 2's energy to cover. The per-plant plan
            # keeps plant 1's own energy for its own night instead.
            assert r["real"][0]["night"] > 4.0, r["real"][0]["night"]
            assert r["per_planned_night"][0] < 1.0, r["per_planned_night"][0]
    print()


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as e:
                failed += 1
                print("FAIL", name, e)
    sys.exit(1 if failed else 0)
