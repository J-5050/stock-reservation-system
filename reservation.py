from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Iterable


class ReservationState(str, Enum):
    ACTIVE = "ACTIVE"
    CONFIRMED = "CONFIRMED"
    RELEASED = "RELEASED"


class InsufficientStockError(Exception):
    pass


class InvalidReservationError(Exception):
    pass


class _ExpiredReservationError(InvalidReservationError):
    pass


class Reservation:
    def __init__(
        self,
        reservation_id: str,
        order_id: str,
        sku: str,
        quantity: int,
        status: ReservationState,
        expires_at: datetime,
        created_at: datetime,
        confirmed_at: datetime | None = None,
    ) -> None:
        self.reservation_id = reservation_id
        self.order_id = order_id
        self.sku = sku
        self.quantity = quantity
        self.status = status
        self.expires_at = expires_at
        self.created_at = created_at
        self.confirmed_at = confirmed_at

    def __repr__(self) -> str:
        return (
            f"Reservation(reservation_id={self.reservation_id!r}, order_id={self.order_id!r}, "
            f"sku={self.sku!r}, quantity={self.quantity}, status={self.status.value!r})"
        )


UTC = timezone.utc


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _format_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class ReservationService:
    """SQLite-backed stock reservations with atomic write transactions."""

    def __init__(
        self,
        database_path: str | Path,
        default_reservation_minutes: int = 15,
        busy_timeout_ms: int = 5000,
    ) -> None:
        if default_reservation_minutes <= 0:
            raise ValueError("default_reservation_minutes must be positive")
        self.database_path = str(database_path)
        self.default_reservation_minutes = default_reservation_minutes
        self.busy_timeout_ms = busy_timeout_ms
        self._lock = threading.RLock()
        self._connection = self._open_connection()
        self._initialize_schema()

    def _open_connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=self.busy_timeout_ms / 1000,
            check_same_thread=False,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    def _initialize_schema(self) -> None:
        with self._lock:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS inventory (
                    sku TEXT PRIMARY KEY,
                    available_qty INTEGER NOT NULL CHECK (available_qty >= 0),
                    reserved_qty INTEGER NOT NULL CHECK (reserved_qty >= 0),
                    sold_qty INTEGER NOT NULL CHECK (sold_qty >= 0),
                    version INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS reservations (
                    id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    sku TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK (quantity > 0),
                    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'CONFIRMED', 'RELEASED')),
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    confirmed_at TEXT,
                    FOREIGN KEY (sku) REFERENCES inventory(sku),
                    UNIQUE(order_id, sku)
                );

                CREATE INDEX IF NOT EXISTS idx_reservations_active_expiry
                    ON reservations(status, expires_at);
                """
            )

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def add_stock(self, sku: str, quantity: int) -> int:
        sku = _validate_sku(sku)
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        with self._transaction() as connection:
            row = connection.execute("SELECT available_qty FROM inventory WHERE sku = ?", (sku,)).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO inventory(sku, available_qty, reserved_qty, sold_qty, version) VALUES (?, ?, 0, 0, 1)",
                    (sku, quantity),
                )
            else:
                connection.execute(
                    "UPDATE inventory SET available_qty = available_qty + ?, version = version + 1 WHERE sku = ?",
                    (quantity, sku),
                )
            result = connection.execute("SELECT available_qty FROM inventory WHERE sku = ?", (sku,)).fetchone()
            return int(result["available_qty"])

    def reserve(
        self,
        order_id: str,
        sku: str,
        quantity: int,
        expires_in_minutes: int | None = None,
    ) -> Reservation:
        order_id = _validate_id(order_id, "order_id")
        sku = _validate_sku(sku)
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        ttl = self.default_reservation_minutes if expires_in_minutes is None else expires_in_minutes
        if ttl <= 0:
            raise ValueError("expires_in_minutes must be positive")

        now = _utc_now()
        expires_at = now + timedelta(minutes=ttl)
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM reservations WHERE order_id = ? AND sku = ?",
                (order_id, sku),
            ).fetchone()
            if existing:
                if int(existing["quantity"]) != quantity:
                    raise InvalidReservationError("The same order and SKU already has a different quantity")
                if existing["status"] == ReservationState.RELEASED.value:
                    raise InvalidReservationError("The reservation was already released and cannot be retried")
                return _row_to_reservation(existing)

            row = connection.execute(
                "SELECT available_qty, reserved_qty, sold_qty, version FROM inventory WHERE sku = ?",
                (sku,),
            ).fetchone()
            if row is None:
                raise InsufficientStockError("SKU does not exist")
            available = int(row["available_qty"])
            if quantity > available:
                raise InsufficientStockError(
                    f"Only {available} unit(s) available for SKU {sku}; requested {quantity}"
                )

            reservation_id = str(uuid.uuid4())
            connection.execute(
                "UPDATE inventory SET available_qty = available_qty - ?, reserved_qty = reserved_qty + ?, version = version + 1 WHERE sku = ?",
                (quantity, quantity, sku),
            )
            connection.execute(
                """INSERT INTO reservations
                   (id, order_id, sku, quantity, status, expires_at, created_at, confirmed_at)
                   VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, NULL)""",
                (reservation_id, order_id, sku, quantity, _format_utc(expires_at), _format_utc(now)),
            )
            return Reservation(
                reservation_id,
                order_id,
                sku,
                quantity,
                ReservationState.ACTIVE,
                expires_at,
                now,
            )

    def confirm(self, reservation_id: str, now: datetime | None = None) -> Reservation:
        reservation_id = _validate_id(reservation_id, "reservation_id")
        now = (now or _utc_now()).astimezone(UTC)
        with self._transaction() as connection:
            row = connection.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
            if row is None:
                raise InvalidReservationError("Reservation not found")
            if row["status"] == ReservationState.CONFIRMED.value:
                return _row_to_reservation(row)
            if row["status"] == ReservationState.RELEASED.value:
                raise InvalidReservationError("Cannot confirm a released reservation")
            if _parse_utc(row["expires_at"]) <= now:
                self._release_row(connection, row, now)
                connection.execute("COMMIT")
                raise InvalidReservationError("Reservation has expired")

            quantity = int(row["quantity"])
            sku = row["sku"]
            connection.execute(
                "UPDATE inventory SET reserved_qty = reserved_qty - ?, sold_qty = sold_qty + ?, version = version + 1 WHERE sku = ?",
                (quantity, quantity, sku),
            )
            connection.execute(
                "UPDATE reservations SET status = 'CONFIRMED', confirmed_at = ? WHERE id = ?",
                (_format_utc(now), reservation_id),
            )
            updated = connection.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
            return _row_to_reservation(updated)

    def release(self, reservation_id: str, now: datetime | None = None) -> Reservation:
        reservation_id = _validate_id(reservation_id, "reservation_id")
        now = (now or _utc_now()).astimezone(UTC)
        with self._transaction() as connection:
            row = connection.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
            if row is None:
                raise InvalidReservationError("Reservation not found")
            if row["status"] == ReservationState.RELEASED.value:
                return _row_to_reservation(row)
            if row["status"] == ReservationState.CONFIRMED.value:
                raise InvalidReservationError("Cannot release a confirmed reservation")
            self._release_row(connection, row, now)
            updated = connection.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
            return _row_to_reservation(updated)

    def release_expired(self, now: datetime | None = None) -> int:
        now = (now or _utc_now()).astimezone(UTC)
        released = 0
        with self._transaction() as connection:
            rows: Iterable[sqlite3.Row] = connection.execute(
                "SELECT * FROM reservations WHERE status = 'ACTIVE' AND expires_at <= ?",
                (_format_utc(now),),
            ).fetchall()
            for row in rows:
                self._release_row(connection, row, now)
                released += 1
        return released

    def _release_row(self, connection: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> None:
        quantity = int(row["quantity"])
        sku = row["sku"]
        connection.execute(
            "UPDATE inventory SET reserved_qty = reserved_qty - ?, available_qty = available_qty + ?, version = version + 1 WHERE sku = ?",
            (quantity, quantity, sku),
        )
        connection.execute(
            "UPDATE reservations SET status = 'RELEASED' WHERE id = ?",
            (row["id"],),
        )

    def inventory(self, sku: str) -> dict[str, int]:
        sku = _validate_sku(sku)
        with self._lock:
            row = self._connection.execute(
                "SELECT available_qty, reserved_qty, sold_qty, version FROM inventory WHERE sku = ?",
                (sku,),
            ).fetchone()
        if row is None:
            raise InvalidReservationError("SKU not found")
        return dict(row)

    def start_sweeper(self, interval_seconds: float = 30.0) -> threading.Thread:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")

        def sweep() -> None:
            import time
            while True:
                time.sleep(interval_seconds)
                try:
                    self.release_expired()
                except sqlite3.Error:
                    pass

        thread = threading.Thread(target=sweep, name="reservation-expiry-sweeper", daemon=True)
        thread.start()
        return thread

    def _transaction(self):
        return _ImmediateTransaction(self)


def _row_to_reservation(row: sqlite3.Row) -> Reservation:
    confirmed_at = _parse_utc(row["confirmed_at"]) if row["confirmed_at"] else None
    return Reservation(
        row["id"],
        row["order_id"],
        row["sku"],
        int(row["quantity"]),
        ReservationState(row["status"]),
        _parse_utc(row["expires_at"]),
        _parse_utc(row["created_at"]),
        confirmed_at,
    )


def _validate_sku(sku: str) -> str:
    sku = sku.strip()
    if not sku:
        raise ValueError("sku must not be empty")
    return sku


def _validate_id(value: str, field_name: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError(f"{field_name} must not be empty")
    return value


class _ImmediateTransaction:
    def __init__(self, service: ReservationService) -> None:
        self.service = service

    def __enter__(self) -> sqlite3.Connection:
        self.service._lock.acquire()
        connection = self.service._connection
        connection.execute("BEGIN IMMEDIATE")
        return connection

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        connection = self.service._connection
        try:
            if exc_type is None:
                connection.execute("COMMIT")
            elif connection.in_transaction:
                connection.execute("ROLLBACK")
        finally:
            self.service._lock.release()
        return False
