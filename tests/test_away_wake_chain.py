"""A wake held by an away window moves past every window that adjoins or overlaps it."""

from datetime import datetime

from coworker_bench.environment.coordinator.deliveries import DeliveriesConfig


def _t(hhmm: str) -> datetime:
    return datetime.fromisoformat(f"2025-01-06T{hhmm}:00+00:00")


def _cfg(*spans):
    return DeliveriesConfig(away_windows={"a": [(_t(a), _t(b)) for a, b in spans]})


def test_back_to_back_windows_wake_after_the_last():
    assert _cfg(("10:00", "11:00"), ("11:00", "12:00")).wake_at("a", _t("10:30")) == _t("12:00")


def test_three_adjoining_windows():
    cfg = _cfg(("10:00", "11:00"), ("11:00", "12:00"), ("12:00", "13:00"))
    assert cfg.wake_at("a", _t("10:00")) == _t("13:00")


def test_overlapping_windows_wake_after_the_union():
    assert _cfg(("10:00", "11:30"), ("11:00", "12:00")).wake_at("a", _t("10:30")) == _t("12:00")


def test_notice_delay_landing_in_the_first_of_two_adjoining_windows():
    cfg = DeliveriesConfig(
        wake_delay_seconds=600, away_windows={"a": [(_t("11:00"), _t("12:00")), (_t("12:00"), _t("13:00"))]}
    )
    assert cfg.wake_at("a", _t("10:55")) == _t("13:00")


def test_separate_windows_and_open_time_are_unchanged():
    cfg = DeliveriesConfig(
        wake_delay_seconds=0, away_windows={"a": [(_t("10:00"), _t("11:00")), (_t("11:30"), _t("12:00"))]}
    )
    assert cfg.wake_at("a", _t("10:30")) == _t("11:00")
    assert cfg.wake_at("a", _t("11:10")) == _t("11:10")
