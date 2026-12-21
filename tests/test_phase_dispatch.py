"""Per-phase dispatch through the real coordinator, with Home Assistant stubbed.

Synthetic prices and states only (no household data). Checks that with
`Per-phase planning` on each plant gets its own mode + limits, that with it off
the pooled path (even export split) is unchanged, and that REBALANCE is gone.
"""

from __future__ import annotations

import asyncio
import math
import pathlib
import sys
import types
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Australia/Sydney")
PKG = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "sentinel"


def _mod(name, **kw):
    m = types.ModuleType(name)
    m.__dict__.update(kw)
    sys.modules[name] = m
    return m


class _Clock:
    now = datetime(2026, 12, 17, 18, 0, tzinfo=TZ)


class _Store:
    def __init__(self, hass, version, key):
        pass

    async def async_load(self):
        return None

    async def async_save(self, data):
        pass


class _DUC:
    def __init__(self, hass, logger, name=None, update_interval=None):
        self.hass = hass

    def __class_getitem__(cls, item):
        return cls


def _install_stubs():
    dt_util = types.SimpleNamespace(
        now=lambda: _Clock.now,
        as_utc=lambda d: d.astimezone(timezone.utc),
        as_local=lambda d: d.astimezone(TZ),
        DEFAULT_TIME_ZONE=TZ,
        get_default_time_zone=lambda: TZ,
    )
    _mod("homeassistant")
    _mod("homeassistant.core", HomeAssistant=object, Event=object,
         callback=lambda f: f, ServiceCall=object)
    _mod("homeassistant.helpers")
    _mod("homeassistant.helpers.storage", Store=_Store)
    _mod("homeassistant.util", dt=dt_util)
    _mod("homeassistant.helpers.update_coordinator",
         DataUpdateCoordinator=_DUC, UpdateFailed=Exception)
    _mod("homeassistant.helpers.event",
         async_track_state_change_event=lambda *a, **k: None)
    _mod("homeassistant.helpers.device_registry",
         DeviceEntryType=types.SimpleNamespace(SERVICE="service"))
    _mod("homeassistant.helpers.entity", DeviceInfo=dict)
    pkg = types.ModuleType("sentinel")
    pkg.__path__ = [str(PKG)]
    sys.modules["sentinel"] = pkg


_install_stubs()
from sentinel import const as K  # noqa: E402
from sentinel import coordinator as C  # noqa: E402
from sentinel import planner as P  # noqa: E402


class _St:
    def __init__(self, v, attrs=None):
        self.state = str(v)
        self.attributes = attrs or {}


def _prices(channel, now):
    out = []
    for m in range(0, 36 * 60, 30):
        t = now + timedelta(minutes=m)
        hr = t.hour
        if channel == "feed_in":
            p = 0.40 if 18 <= hr < 19 else 0.02
        else:
            p = 0.45 if 17 <= hr < 21 else (0.25 if 6 <= hr < 17 else 0.20)
        out.append({
            "start_time": (t + timedelta(seconds=1)).isoformat(),
            "end_time": (t + timedelta(minutes=30)).isoformat(),
            "duration": 30, "per_kwh": p, "advanced_price_predicted": p,
            "advanced_price_low": p, "advanced_price_high": p,
            "descriptor": "neutral",
        })
    return out


def _solcast(now):
    rows = []
    start = now.replace(hour=0, minute=0)
    for h in range(96):
        t = start + timedelta(minutes=30 * h)
        hr = t.hour + t.minute / 60
        kw = max(0.0, 18 * math.sin(math.pi * (hr - 6) / 14)) if 6 <= hr <= 20 else 0.0
        rows.append({"period_start": t.isoformat(), "pv_estimate": kw})
    return rows


def _coordinator(soc_1, soc_2, options=None):
    data = {getattr(K, n): "sensor." + getattr(K, n) for n in dir(K) if n.startswith("CONF_")}
    data[K.CONF_CAPACITY_KWH] = 24.5
    entry = types.SimpleNamespace(entry_id="t", options=options or {}, data=data)
    states = {
        data[K.CONF_SOC_1]: _St(soc_1), data[K.CONF_SOC_2]: _St(soc_2),
        data[K.CONF_BACKUP_SOC_1]: _St(10), data[K.CONF_BACKUP_SOC_2]: _St(10),
        K.GRID_CONNECTION_1: _St("On Grid"), K.GRID_CONNECTION_2: _St("On Grid"),
        K.AMBER_FEED_IN_PRICE: _St(0.40), K.AMBER_GENERAL_PRICE: _St(0.45),
        K.LOAD_POWER_1: _St(1.5), K.LOAD_POWER_2: _St(1.0),
        K.PV_POWER_1: _St(0.5), K.PV_POWER_2: _St(0.3),
    }

    async def run_job(f, *a):
        return f(*a)

    hass = types.SimpleNamespace(
        states=types.SimpleNamespace(get=states.get), async_add_executor_job=run_job,
    )
    co = C.SentinelCoordinator(hass, entry)
    states[co._solcast_today_entity()] = _St(1, {"detailedForecast": _solcast(_Clock.now)})

    async def fetch(channel="general"):
        return _prices(channel, _Clock.now)

    co._async_fetch_amber_forecasts = fetch
    calls = []

    async def set_mode(entity, mode):
        calls.append((entity, mode))

    async def set_limit(entity, value):
        calls.append((entity, round(value, 2)))

    co._call_service_set_mode = set_mode
    co._call_service_set_limit = set_limit
    return co, data, calls


async def _cycle(co, mean_soc):
    await co._async_update_plan(mean_soc)
    co._evaluate_plan(mean_soc)
    co._evaluate_plant_plans()
    if co._opts[K.OPT_PHASE_PLANNING]:
        acts = [d["action"] for d in co._plant_decisions]
        co._plan_charge_active = P.ACTION_CHARGE in acts
        co._plan_export_active = P.ACTION_EXPORT in acts


def _last(calls, entity):
    vals = [v for e, v in calls if e == entity]
    return vals[-1] if vals else None


def test_phase_planning_drives_each_plant_on_its_own_plan():
    # Plant 1 full, plant 2 near its floor at the 18:00 feed-in peak: only plant
    # 1 has energy to sell; plant 2 must keep its own for its own evening.
    co, data, calls = _coordinator(92, 30, {
        K.OPT_PHASE_PLANNING: True, "plan_export_enabled": True,
    })

    async def go():
        await _cycle(co, 61)
        mode = co._evaluate_priority(92, 30, 10, 10, 61)
        await co._apply_mode(mode)
        return mode

    mode = asyncio.run(go())
    d1, d2 = co._plant_decisions
    assert d1["action"] == P.ACTION_EXPORT, d1
    assert d2["action"] != P.ACTION_EXPORT, d2
    assert mode == K.MODE_PLAN_EXPORT
    assert _last(calls, data[K.CONF_MODE_1]) == K.MODE_COMMAND_DISCHARGING_PV_FIRST
    assert _last(calls, data[K.CONF_MODE_2]) == K.MODE_MAXIMUM_SELF_CONSUMPTION
    assert 0 < _last(calls, data[K.CONF_EXPORT_LIMIT_1]) <= K.DEFAULT_MAX_GRID_LIMIT
    assert _last(calls, data[K.CONF_EXPORT_LIMIT_2]) == K.DEFAULT_MAX_GRID_LIMIT
    # Limit before mode on the commanded plant: never a stale 12 kW start.
    i_lim = calls.index((data[K.CONF_EXPORT_LIMIT_1], _last(calls, data[K.CONF_EXPORT_LIMIT_1])))
    i_mode = calls.index((data[K.CONF_MODE_1], K.MODE_COMMAND_DISCHARGING_PV_FIRST))
    assert i_lim < i_mode
    out = co._plant_plan_data()
    assert out["plant_plans"][0]["action"] == P.ACTION_EXPORT
    assert out["phase_plan_gain"] is not None


def test_phase_planning_respects_mode_switches():
    # Planner Export off: a plant whose plan says EXPORT is not driven.
    co, data, calls = _coordinator(92, 30, {K.OPT_PHASE_PLANNING: True})
    asyncio.run(_cycle(co, 61))
    assert co._plant_decisions[0]["action"] == P.ACTION_EXPORT
    assert co._evaluate_priority(92, 30, 10, 10, 61) != K.MODE_PLAN_EXPORT


def test_off_keeps_pooled_path_with_even_split():
    co, data, calls = _coordinator(92, 30, {"plan_export_enabled": True})

    async def go():
        await _cycle(co, 61)
        await co._async_apply_morning_export(10.0)

    asyncio.run(go())
    # Plant decisions still computed (shadow) but the pooled flags are the
    # pooled plan's; the export split is even (SOC-equalising split retired).
    assert co._plant_decisions[0]["action"] == P.ACTION_EXPORT
    assert _last(calls, data[K.CONF_EXPORT_LIMIT_1]) == 5.0
    assert _last(calls, data[K.CONF_EXPORT_LIMIT_2]) == 5.0


def test_rebalance_retired():
    assert not hasattr(K, "MODE_REBALANCE")
    co, _, _ = _coordinator(90, 20)
    assert not hasattr(co, "_async_apply_rebalance")
    assert all("REBALANCE" not in m for m in co._mode_enabled)


def _force(pp_list, which, action):
    """Make every plant's `which` plan ('cautious' / 'spare') say `action`."""
    import dataclasses
    for pp in pp_list:
        plan = getattr(pp, which)
        orig = plan.slot_at
        plan.slot_at = (lambda o: lambda t: dataclasses.replace(o(t), action=action))(orig)


def test_battery_export_needs_spare_plan_to_agree():
    # Plant 1 drains to sell at the peak. If the lean "spare" plan (more load,
    # less sun) says SELF for this slot, the sale only pays on a good guess:
    # hold the energy. Checked on a fresh decision (no hold in force).
    co, data, calls = _coordinator(92, 30, {
        K.OPT_PHASE_PLANNING: True, "plan_export_enabled": True,
    })
    asyncio.run(_cycle(co, 61))
    assert co._plant_decisions[0]["action"] == P.ACTION_EXPORT
    slot = co._plant_plans[0].plan.slot_at(_Clock.now)
    assert slot.soc_end < slot.soc_start  # a battery (draining) export
    _force(co._plant_plans, "spare", P.ACTION_SELF)
    co._plant_held = [(P.ACTION_SELF, None)] * 2
    co._plant_decisions = [C._idle_decision(), C._idle_decision()]
    co._evaluate_plant_plans()
    assert co._plant_decisions[0]["action"] != P.ACTION_EXPORT
    # Pooled path unchanged: still gated on its cautious plan.
    co._plan_cautious.slot_at = lambda t: None
    co._evaluate_plan(61)
    assert not co._plan_export_active


def test_full_pack_sells_without_spare_check():
    co, data, calls = _coordinator(98, 30, {
        K.OPT_PHASE_PLANNING: True, "plan_export_enabled": True,
    })
    asyncio.run(_cycle(co, 64))
    _force(co._plant_plans, "spare", P.ACTION_SELF)
    co._plant_held = [(P.ACTION_SELF, None)] * 2
    co._evaluate_plant_plans()
    assert co._plant_decisions[0]["action"] == P.ACTION_EXPORT


def test_hold_stops_flapping_but_not_hard_stops():
    co, data, calls = _coordinator(92, 30, {
        K.OPT_PHASE_PLANNING: True, "plan_export_enabled": True,
    })
    t0 = _Clock.now
    spike = C.PLANT_SPIKE_PRICE
    C.PLANT_SPIKE_PRICE = 1.0  # the synthetic 40c peak is not a spike here
    try:
        asyncio.run(_cycle(co, 61))
        assert co._plant_decisions[0]["action"] == P.ACTION_EXPORT
        rate = co._plant_decisions[0]["rate_kw"]
        # 5 min later the plan wobbles to SELF: keep selling, same rate.
        _Clock.now = t0 + timedelta(minutes=5)
        _force(co._plant_plans, "plan", P.ACTION_SELF)
        co._evaluate_plant_plans()
        d = co._plant_decisions[0]
        assert d["action"] == P.ACTION_EXPORT and d["rate_kw"] == rate, d
        assert "held_until" in d["detail"]
        # After the hold the wobble is acted on, and SELF is then held too.
        _Clock.now = t0 + timedelta(minutes=16)
        co._evaluate_plant_plans()
        assert co._plant_decisions[0]["action"] == P.ACTION_SELF
        _force(co._plant_plans, "plan", P.ACTION_EXPORT)
        _Clock.now = t0 + timedelta(minutes=20)
        co._evaluate_plant_plans()
        assert co._plant_decisions[0]["action"] == P.ACTION_SELF  # no re-entry yet
        _Clock.now = t0 + timedelta(minutes=32)
        co._evaluate_plant_plans()
        assert co._plant_decisions[0]["action"] == P.ACTION_EXPORT
        # A hard stop ends a young hold at once: feed-in goes negative.
        _Clock.now = t0 + timedelta(minutes=34)
        co.hass.states.get(K.AMBER_FEED_IN_PRICE).state = "-0.02"
        co._evaluate_plant_plans()
        assert co._plant_decisions[0]["action"] == P.ACTION_SELF
        # A spike breaks a young SELF hold.
        _Clock.now = t0 + timedelta(minutes=36)
        co.hass.states.get(K.AMBER_FEED_IN_PRICE).state = "1.50"
        co._evaluate_plant_plans()
        assert co._plant_decisions[0]["action"] == P.ACTION_EXPORT
    finally:
        _Clock.now = t0
        C.PLANT_SPIKE_PRICE = spike


def test_morning_export_stands_aside_under_phase_planning():
    co, data, calls = _coordinator(80, 80, {
        K.OPT_PHASE_PLANNING: True, "morning_export_enabled": True,
    })
    co._check_morning_export_conditions = lambda soc: True
    assert co._evaluate_priority(80, 80, 10, 10, 80) != K.MODE_MORNING_EXPORT
    co._opts[K.OPT_PHASE_PLANNING] = False
    assert co._evaluate_priority(80, 80, 10, 10, 80) == K.MODE_MORNING_EXPORT


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as e:
                failed += 1
                print("FAIL", name, repr(e))
    sys.exit(1 if failed else 0)
