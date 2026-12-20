"""Unit tests for courier matching selection rules (API-04, API-10)."""

from datetime import UTC, datetime, timedelta

import pytest

from delivery.matching import (
    CourierCandidate,
    OrderCandidate,
    courier_idle_since,
    match_one,
    select_best_courier,
    select_next_order,
)


def _ts(minutes: int) -> datetime:
    return datetime(2026, 12, 15, 12, 0, tzinfo=UTC) + timedelta(
        minutes=minutes
    )


def test_select_next_order_fifo_and_tie_breaker():
    orders = [
        OrderCandidate(id=20, zone_id=1, status="created", created_at=_ts(5)),
        OrderCandidate(id=12, zone_id=1, status="created", created_at=_ts(0)),
        OrderCandidate(id=10, zone_id=1, status="created", created_at=_ts(0)),
        OrderCandidate(id=1, zone_id=1, status="assigned", created_at=_ts(-5)),
        OrderCandidate(id=2, zone_id=2, status="created", created_at=_ts(-10)),
    ]
    selected = select_next_order(orders, zone_id=1)
    assert selected is not None
    assert selected.id == 10


def test_select_next_order_empty_or_no_waiting():
    assert select_next_order([], zone_id=1) is None
    orders = [
        OrderCandidate(id=1, zone_id=1, status="delivered", created_at=_ts(0)),
        OrderCandidate(id=2, zone_id=1, status="cancelled", created_at=_ts(0)),
        OrderCandidate(id=3, zone_id=2, status="created", created_at=_ts(0)),
    ]
    assert select_next_order(orders, zone_id=1) is None


def test_courier_idle_since_uses_last_released_or_opened():
    fresh = CourierCandidate(
        shift_id=1, courier_id=1, zone_id=1, opened_at=_ts(0)
    )
    released = CourierCandidate(
        shift_id=2,
        courier_id=2,
        zone_id=1,
        opened_at=_ts(-60),
        last_released_at=_ts(-1),
    )
    assert courier_idle_since(fresh) == _ts(0)
    assert courier_idle_since(released) == _ts(-1)


def test_select_best_courier_filters_and_orders_by_idle_then_id():
    candidates = [
        CourierCandidate(
            shift_id=1,
            courier_id=5,
            zone_id=1,
            opened_at=_ts(-60),
            last_released_at=_ts(-1),
        ),
        CourierCandidate(
            shift_id=2,
            courier_id=4,
            zone_id=1,
            opened_at=_ts(-30),
            last_released_at=None,
        ),
        CourierCandidate(
            shift_id=3,
            courier_id=2,
            zone_id=1,
            opened_at=_ts(-30),
            last_released_at=None,
        ),
        CourierCandidate(
            shift_id=4,
            courier_id=1,
            zone_id=1,
            opened_at=_ts(-90),
            has_active_order=True,
        ),
        CourierCandidate(
            shift_id=5,
            courier_id=3,
            zone_id=1,
            opened_at=_ts(-120),
            closed_at=_ts(-5),
        ),
        CourierCandidate(
            shift_id=6,
            courier_id=6,
            zone_id=2,
            opened_at=_ts(-120),
        ),
    ]
    selected = select_best_courier(candidates, zone_id=1)
    assert selected is not None
    assert selected.courier_id == 2


def test_select_best_courier_new_shift_resets_idle_history():
    candidates = [
        CourierCandidate(
            shift_id=10,
            courier_id=1,
            zone_id=1,
            opened_at=_ts(-10),
            last_released_at=None,
        ),
        CourierCandidate(
            shift_id=11,
            courier_id=2,
            zone_id=1,
            opened_at=_ts(-60),
            last_released_at=_ts(-20),
        ),
    ]
    selected = select_best_courier(candidates, zone_id=1)
    assert selected is not None
    assert selected.courier_id == 2


def test_select_best_courier_returns_none_when_all_unavailable():
    candidates = [
        CourierCandidate(
            shift_id=1,
            courier_id=1,
            zone_id=1,
            opened_at=_ts(-60),
            has_active_order=True,
        ),
        CourierCandidate(
            shift_id=2,
            courier_id=2,
            zone_id=1,
            opened_at=_ts(-60),
            closed_at=_ts(-10),
        ),
    ]
    assert select_best_courier(candidates, zone_id=1) is None


@pytest.mark.parametrize("bad_zone_id", [0, -1, -100, True, False, "1", None])
def test_match_one_rejects_invalid_zone_id(bad_zone_id):
    with pytest.raises(ValueError):
        match_one(bad_zone_id)
