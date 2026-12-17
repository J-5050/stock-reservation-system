from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from stock_reservation.locale_in import format_inr, format_indian_number, format_ist
from stock_reservation.reservation import (
    InsufficientStockError,
    InvalidReservationError,
    ReservationService,
    ReservationState,
)


@pytest.fixture
def service():
    with TemporaryDirectory() as directory:
        instance = ReservationService(
            Path(directory) / "stock.db",
            default_reservation_minutes=15,
        )
        yield instance
        instance.close()


def test_parallel_reservations_never_oversell(service):
    service.add_stock("SAREE-BLUE-M", 10)

    def reserve(index: int):
        return service.reserve(f"order-{index}", "SAREE-BLUE-M", 1)

    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [executor.submit(reserve, index) for index in range(50)]

    successes = []
    failures = []
    for future in futures:
        try:
            successes.append(future.result())
        except InsufficientStockError:
            failures.append(True)

    assert len(successes) == 10
    assert len(failures) == 40
    assert service.inventory("SAREE-BLUE-M") == {
        "available_qty": 0,
        "reserved_qty": 10,
        "sold_qty": 0,
        "version": 11,
    }


def test_confirm_moves_reserved_stock_to_sold(service):
    service.add_stock("KURTA-RED-L", 5)
    reservation = service.reserve("order-101", "KURTA-RED-L", 2)

    confirmed = service.confirm(reservation.reservation_id)

    assert confirmed.status == ReservationState.CONFIRMED
    assert service.inventory("KURTA-RED-L") == {
        "available_qty": 3,
        "reserved_qty": 0,
        "sold_qty": 2,
        "version": 3,
    }


def test_expired_reservation_is_released_by_sweeper(service):
    service.add_stock("LEHENGA-PINK-S", 3)
    reservation = service.reserve(
        "order-102",
        "LEHENGA-PINK-S",
        2,
        expires_in_minutes=1,
    )

    released_count = service.release_expired(
        reservation.expires_at + timedelta(seconds=1)
    )

    assert released_count == 1
    assert service.inventory("LEHENGA-PINK-S") == {
        "available_qty": 3,
        "reserved_qty": 0,
        "sold_qty": 0,
        "version": 3,
    }
    assert service.release(reservation.reservation_id).status == ReservationState.RELEASED


def test_retry_is_idempotent_and_quantity_mismatch_is_rejected(service):
    service.add_stock("DRESS-GREEN-M", 4)
    first = service.reserve("order-103", "DRESS-GREEN-M", 2)
    retried = service.reserve("order-103", "DRESS-GREEN-M", 2)

    assert retried.reservation_id == first.reservation_id
    assert service.inventory("DRESS-GREEN-M")["reserved_qty"] == 2

    with pytest.raises(InvalidReservationError):
        service.reserve("order-103", "DRESS-GREEN-M", 3)


def test_confirm_rejects_expired_reservation(service):
    service.add_stock("SHAWL-IVORY", 2)
    reservation = service.reserve(
        "order-104",
        "SHAWL-IVORY",
        1,
        expires_in_minutes=1,
    )

    with pytest.raises(InvalidReservationError, match="expired"):
        service.confirm(reservation.reservation_id, reservation.expires_at + timedelta(seconds=1))

    assert service.inventory("SHAWL-IVORY")["available_qty"] == 2


def test_india_locale_formatting():
    assert format_indian_number(1234567) == "12,34,567"
    assert format_inr(1234567.89) == "₹12,34,567.89"

    utc = datetime(2026, 1, 2, 18, 30, tzinfo=timezone.utc)
    assert format_ist(utc) == "03/01/2026 00:00:00 IST"
