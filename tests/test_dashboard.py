"""Tests of the traffic light, the measured trend and the page data without a database."""

from datetime import datetime, timedelta, timezone

from app import config, data
from app.status import classify_level, trend

T0 = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def test_classify_level_covers_all_zones():
    assert classify_level(config.LEVEL_LOW_CM - 1).key == "stop"
    assert classify_level(config.LEVEL_LOW_CM + 1).key == "caution"
    assert classify_level((config.LEVEL_LOW_CM + config.LEVEL_HIGH_CM) / 2).key == "ok"
    assert classify_level(config.LEVEL_HIGH_CM - 1).key == "caution"
    assert classify_level(config.LEVEL_HIGH_CM + 1).key == "stop"


def _series(values, step_min=15):
    return [(T0 + timedelta(minutes=i * step_min), v) for i, v in enumerate(values)]


def test_trend_uses_measurements_three_hours_back():
    rising = _series([100] * 12 + [110])  # 13 values, 3 h apart from first to last
    assert trend(rising)["text"] == "steigend" and trend(rising)["change"] == 10
    assert trend(_series([100] * 12 + [95]))["text"] == "fallend"
    assert trend(_series([100] * 12 + [101]))["text"] == "stabil"


def test_trend_needs_a_value_near_three_hours_ago():
    assert trend(_series([100, 101])) is None  # only 15 minutes of data
    assert trend([]) is None
    gap = [(T0, 100.0), (T0 + timedelta(hours=5), 120.0)]
    assert trend(gap) is None


def test_dummy_snapshot_has_every_part(monkeypatch):
    monkeypatch.setattr(config, "DATA_PROVIDER", "dummy")
    snap = data.snapshot(T0)
    assert snap["is_placeholder"]
    assert snap["current"]["status"]["key"] in {"ok", "caution", "stop"}
    assert len(snap["history"]) == config.HISTORY_HOURS * 4 + 1
    assert [lead["hours"] for lead in snap["forecast"]["leads"]] == [1, 3]
    assert [s["station_id"] for s in snap["upstream"]] == [s for s, _, _ in config.UPSTREAM]
    assert snap["history"][-1]["time"].endswith("Z")
    for point in snap["forecast"]["points"]:
        assert point["lower_cm"] <= point["level_cm"] <= point["upper_cm"]


def test_stale_flags(monkeypatch):
    monkeypatch.setattr(config, "DATA_PROVIDER", "dummy")
    snap = data._dummy_snapshot(T0)
    assert not snap["current"]["stale"] and not snap["forecast"]["stale"]
    old = data._current(_series([100]), None, T0 + timedelta(hours=5))
    assert old["stale"] and old["age_min"] == 300
