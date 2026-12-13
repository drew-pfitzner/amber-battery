"""Offline tests for the forecast planner (no Home Assistant needed).

Run: python3 tests/test_planner.py   (or pytest)
"""
from datetime import datetime, timedelta, timezone
import importlib.util
import pathlib
import sys
from zoneinfo import ZoneInfo

_PATH = pathlib.Path(__file__).parent.parent / "custom_components/sentinel/planner.py"
_spec = importlib.util.spec_from_file_location("planner", _PATH)
P = importlib.util.module_from_spec(_spec)
sys.modules["planner"] = P
_spec.loader.exec_module(P)

TZ = ZoneInfo("Australia/Sydney")
START = datetime(2026, 12, 14, 6, 0, tzinfo=TZ).astimezone(timezone.utc)


def amber(prices, start=START, low=None):
    """Half-hour Amber-style intervals from a list of prices."""
    out = []
    for i, p in enumerate(prices):
        s = start + timedelta(minutes=30 * i)
        out.append({
            "start_time": (s + timedelta(seconds=1)).isoformat(),
            "end_time": (s + timedelta(minutes=30)).isoformat(),
            "duration": 30, "per_kwh": p,
            "advanced_price_predicted": p,
            "advanced_price_low": low[i] if low else p,
            "advanced_price_high": p, "descriptor": "neutral",
        })
    return out


def make(imp, exp, pv=None, load=0.75, exp_low=None, soc=50.0, floor=False, **kw):
    n = len(imp)
    pv = pv or [0.0] * n
    slots = P.build_slots(
        amber(imp), amber(exp, low=exp_low), START,
        pv_kw_at=lambda t: pv[int((t - START).total_seconds() // 1800)],
        load_kwh_at=lambda t: load,
    )
    p = P.Params(**kw)
    if floor:
        P.apply_evening_floor(slots, reserve_kwh=p.export_floor_kwh,
                              load_kwh_at=lambda t: load, tz=TZ)
    return slots, p, P.solve(slots, soc, p), P.solve(slots, soc, p, cautious=True)


def test_flat_prices_do_nothing():
    _, _, plan, _ = make([0.30] * 24, [0.10] * 24)
    assert all(s.action == P.ACTION_SELF for s in plan.slots)
    assert abs(plan.gain) < 0.05


def test_spike_is_sold_and_bought_back_cheap():
    # 06:00–18:00. Feed-in spikes to $1.00 at 10:00–11:00; import stays 0.25.
    imp = [0.25] * 24
    exp = [0.08] * 24
    exp[8:10] = [1.00, 1.00]
    _, p, plan, _ = make(imp, exp, soc=90.0)
    sold = [s for s in plan.slots[8:10] if s.action == P.ACTION_EXPORT]
    assert len(sold) == 2
    assert all(-s.grid_kwh >= p.export_kw * 0.5 - 0.3 for s in sold)  # full rate
    assert plan.gain > 5


def test_no_sale_when_buyback_dearer():
    # Feed-in 0.30 now, but import 0.60 later with no solar: keep it.
    imp = [0.30] * 4 + [0.60] * 20
    exp = [0.30] * 4 + [0.10] * 20
    _, _, plan, _ = make(imp, exp, soc=60.0)
    assert all(s.action != P.ACTION_EXPORT for s in plan.slots[:4])


def test_cheap_import_charges_for_dear_evening():
    # Import 0.08 for 3 h, then 0.60. Cautious plan charges too (no export involved).
    imp = [0.08] * 6 + [0.60] * 18
    exp = [0.05] * 24
    _, p, plan, cautious = make(imp, exp, soc=20.0)
    assert any(s.action == P.ACTION_CHARGE for s in cautious.slots[:6])
    top = max(s.soc_end for s in plan.slots[:6])
    assert top <= p.grid_max_kwh / p.capacity_kwh * 100 + 0.01
    assert plan.slots[0].buy_max >= 0.08


def test_cautious_plan_wont_buy_for_uncertain_spike():
    # Predicted spike at 1.00 with a low band of 0.08: predicted plan buys, cautious doesn't.
    imp = [0.20] * 24
    exp = [0.08] * 24
    exp[10:12] = [1.00, 1.00]
    low = [0.08] * 24
    _, _, plan, cautious = make(imp, exp, exp_low=low, soc=20.0)
    assert any(s.action == P.ACTION_CHARGE for s in plan.slots[:10])
    assert not any(s.action == P.ACTION_CHARGE for s in cautious.slots[:10])


def test_evening_floor_holds_cover():
    # Spike 14:00–15:00; evening 16–22 load 0.75/half-hour = 9 kWh.
    imp = [0.25] * 34
    exp = [0.08] * 34
    exp[16:18] = [1.00, 1.00]
    slots, p, plan, _ = make(imp, exp, soc=70.0, floor=True)
    for s, sl in zip(plan.slots, slots):
        if s.action == P.ACTION_EXPORT and s.soc_end < s.soc_start:
            assert s.soc_end / 100 * p.capacity_kwh >= sl.floor_kwh - 0.3
    _, _, free, _ = make(imp, exp, soc=70.0, floor=False)
    assert free.gain >= plan.gain - 1e-6


def test_negative_feed_in_never_sold_into():
    imp = [0.20] * 12
    exp = [-0.05] * 12
    _, _, plan, _ = make(imp, exp, pv=[8.0] * 12, soc=95.0)
    assert all(s.action != P.ACTION_EXPORT or s.soc_end >= s.soc_start for s in plan.slots)


def test_live_price_overrides_first_slot():
    imp = [0.25] * 8
    exp = [0.10] * 8
    slots = P.build_slots(amber(imp), amber(exp), START + timedelta(minutes=10),
                          pv_kw_at=lambda t: 0.0, load_kwh_at=lambda t: 0.5,
                          live_import=1.2, live_feed_in=0.9)
    assert slots[0].exp == 0.9 and slots[0].imp == 1.2
    assert abs(slots[0].hours - 20 / 60) < 1e-9
    # Forecast starting a few minutes after now: the first slot still covers now.
    later = P.build_slots(amber(imp, start=START + timedelta(minutes=30)),
                          amber(exp, start=START + timedelta(minutes=30)),
                          START + timedelta(minutes=27),
                          pv_kw_at=lambda t: 0.0, load_kwh_at=lambda t: 0.5)
    assert later[0].start == START + timedelta(minutes=27)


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
