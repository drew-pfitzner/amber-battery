"""Offline tests for the per-plant profile learner (profiles.py).

Run: python3 tests/test_profiles.py   (or pytest)
The real-data test uses tests/fixtures/stats5_2026-12.json (5-minute recorder
means, gitignored) and is skipped without it.
"""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import pathlib
import sys
from zoneinfo import ZoneInfo

_ROOT = pathlib.Path(__file__).parent.parent
_spec = importlib.util.spec_from_file_location(
    "profiles", _ROOT / "custom_components/sentinel/profiles.py")
PR = importlib.util.module_from_spec(_spec)
sys.modules["profiles"] = PR
_spec.loader.exec_module(PR)

TZ = ZoneInfo("Australia/Sydney")
FIXTURE = _ROOT / "tests/fixtures/stats5_2026-12.json"


def day_stream(day, load=(1.0, 0.5), pv=lambda h: (0.0, 0.0), limited=lambda h: False,
               step_s=60, skip=lambda t: False):
    """Readings every `step_s` across a local day (+ one reading after midnight)."""
    t = datetime(day.year, day.month, day.day, tzinfo=TZ)
    end = t + timedelta(days=1)
    out = []
    while t <= end:
        h = t.hour + t.minute / 60
        if not skip(t):
            out.append((t.astimezone(timezone.utc),
                        PR.Sample(load=load, pv=pv(h), limited=limited(h))))
        t += timedelta(seconds=step_s)
    return out


def sun(h, a=6.0, b=19.0, peak=8.0):
    return max(0.0, peak * (1 - ((h - (a + b) / 2) / ((b - a) / 2)) ** 2))


def test_flat_load_integrates_to_kwh():
    d = datetime(2026, 12, 1)
    recs = PR.integrate(day_stream(d) + day_stream(d + timedelta(days=1)), TZ)
    assert len(recs) == 1 and recs[0]["day"] == "2026-12-01"
    assert all(abs(v - 0.5) < 1e-6 for v in recs[0]["load"][0])   # 1 kW × ½ h
    assert all(abs(v - 0.25) < 1e-6 for v in recs[0]["load"][1])


def test_share_learned_only_in_real_sun():
    d = datetime(2026, 12, 1)
    pv = lambda h: (sun(h) * 0.25, sun(h) * 0.75)
    recs = PR.integrate(day_stream(d, pv=pv) + day_stream(d + timedelta(days=1)), TZ)
    share = recs[0]["share"]
    assert share[2 * 2] is None                     # 02:00 — dark
    assert abs(share[12 * 2] - 0.25) < 1e-6         # noon
    prof = PR.share_profile(recs)
    assert abs(prof[2 * 2] - 0.25) < 1e-6           # dark slots borrow neighbours


def test_limited_half_hours_are_not_learned():
    d = datetime(2026, 12, 1)
    # Plant 1's output looks low 12:00–13:00 because it was curtailed.
    pv = lambda h: ((0.1 if 12 <= h < 13 else 0.5) * sun(h), 0.5 * sun(h))
    lim = lambda h: 12 <= h < 13
    recs = PR.integrate(day_stream(d, pv=pv, limited=lim)
                        + day_stream(d + timedelta(days=1)), TZ)
    assert recs[0]["share"][24] is None and recs[0]["share"][25] is None
    assert abs(PR.share_profile(recs)[24] - 0.5) < 1e-6


def test_missing_day_skipped_and_gap_slot_none():
    d = datetime(2026, 12, 1)
    # Day 1: HA down 00:00–08:00 (a third of the day) → skipped.
    s1 = day_stream(d, skip=lambda t: t.hour < 8)
    # Day 2: down 10:00–10:30 only → that half-hour is None, the day counts.
    s2 = day_stream(d + timedelta(days=1), skip=lambda t: t.hour == 10 and t.minute < 30)
    recs = PR.integrate(s1 + s2 + day_stream(d + timedelta(days=2)), TZ)
    assert [r["day"] for r in recs] == ["2026-12-02"]
    assert recs[0]["load"][0][20] is None
    assert abs(PR.load_profile(recs, 0)[20] - 0.5) < 1e-6  # filled from neighbours


def test_partial_half_hour_scaled_up():
    d = datetime(2026, 12, 1)
    # 15 minutes of 10:00–10:30 missing: the 15 seen are scaled to the slot.
    s = day_stream(d, skip=lambda t: t.hour == 10 and 15 <= t.minute < 30)
    recs = PR.integrate(s + day_stream(d + timedelta(days=1)), TZ)
    assert abs(recs[0]["load"][0][20] - 0.5) < 0.02


def test_recency_weighting():
    recs = []
    for k, v in enumerate([1.0] * 10 + [3.0]):
        recs = PR.add_record(recs, {
            "day": f"2026-12-{k + 1:02d}",
            "load": [[v] * 48, [v] * 48], "share": [None] * 48,
        })
    p = PR.load_profile(recs, 0)[0]
    plain = (10 * 1.0 + 3.0) / 11
    assert p > plain + 0.05          # the newest day counts more than 1/11
    assert p < 3.0
    # Same date again replaces, never duplicates; MAX_DAYS kept.
    recs = PR.add_record(recs, dict(recs[-1], load=[[5.0] * 48] * 2))
    assert len(recs) == 11 and recs[-1]["load"][0][0] == 5.0
    for k in range(30):
        recs = PR.add_record(recs, {"day": f"2027-01-{k + 1:02d}",
                                    "load": [[1.0] * 48] * 2, "share": [None] * 48})
    assert len(recs) == PR.MAX_DAYS


def test_is_limited():
    kw = dict(full_limit_kw=12.0, ceiling_kw=6.8)
    assert not PR.is_limited(80, 0.0, 0.0, **kw)          # pack absorbs the solar
    assert PR.is_limited(99, 0.0, 0.0, **kw)              # full + export blocked
    assert PR.is_limited(99, 12.0, 7.0, **kw)             # full + at DNSP ceiling
    assert not PR.is_limited(99, 12.0, 3.0, **kw)         # full, exporting freely


def test_real_fortnight():
    """On the recorder data: plant 1's share rises through the day (late array),
    plant 1 carries more overnight load, and profiles total ~ the real days."""
    if not FIXTURE.exists():
        print("skip (no fixture)", end=" ")
        return
    d = json.load(open(FIXTURE))
    roles = {
        "load_1": "sensor.sigen_plant_consumed_power",
        "load_2": "sensor.sigen_plant_2_consumed_power",
        "pv_1": "sensor.sigen_plant_pv_power", "pv_2": "sensor.sigen_plant_2_pv_power",
        "soc_1": "sensor.sigen_plant_battery_state_of_charge",
        "soc_2": "sensor.sigen_plant_2_battery_state_of_charge",
    }
    stream = sorted((t, role, v) for role, e in roles.items() for t, v in d[e])
    held, events = {}, []
    for t, role, v in stream:
        held[role] = v
        events.append((datetime.fromtimestamp(t / 1000, timezone.utc),
                       PR.Sample(load=(held.get("load_1"), held.get("load_2")),
                                 pv=(held.get("pv_1"), held.get("pv_2")))))
    recs = PR.integrate(events, TZ)
    assert len(recs) >= 8, len(recs)
    share = PR.share_profile(recs)
    load1, load2 = PR.load_profile(recs, 0), PR.load_profile(recs, 1)
    assert share[8 * 2] < 0.35 and share[18 * 2] > 0.7, (share[16], share[36])
    night = list(range(0, 12)) + list(range(44, 48))
    assert sum(load1[i] for i in night) > sum(load2[i] for i in night)
    assert 25 < sum(load1) < 55 and 15 < sum(load2) < 45, (sum(load1), sum(load2))
    print(f"[{len(recs)} days, load {sum(load1):.1f}/{sum(load2):.1f} kWh, "
          f"share 08:00 {share[16]:.2f} 12:00 {share[24]:.2f} 18:00 {share[36]:.2f}]",
          end=" ")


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
