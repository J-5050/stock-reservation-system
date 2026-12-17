# Ethnic-Wear Stock Reservation Module

A Python module that reserves inventory against orders, prevents overselling under concurrent requests, confirms sales, and releases expired reservations.

## Setup

Requires Python 3.10+ on Windows.

```powershell
cd "C:\Users\JEEL DHARANGA\OneDrive\Desktop\Task - 1"
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install pytest
```

## Run tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

## Usage

```python
from pathlib import Path
from stock_reservation import ReservationService

service = ReservationService(Path("stock.db"), default_reservation_minutes=15)
service.add_stock("SAREE-BLUE-M", 10)
reservation = service.reserve("ORD-001", "SAREE-BLUE-M", 1)

# Convert a successful reservation into a sale.
service.confirm(reservation.reservation_id)

# Release manually, or let the sweeper do it automatically.
service.release_expired()
service.start_sweeper(interval_seconds=30)

print(service.inventory("SAREE-BLUE-M"))
service.close()
```

## Concurrency

SQLite `BEGIN IMMEDIATE` serializes stock changes. The write transaction holds a database lock while inventory and reservations are updated together. Retrying the same order/SKU is idempotent; insufficient stock raises `InsufficientStockError`.

## Expiration

Call `release_expired(now)` directly or start `start_sweeper(interval_seconds)`. It atomically restores expired active reservations to available stock.

## India locale

- Currency: ₹ with lakh/crore grouping.
- Dates: DD/MM/YYYY.
- Timestamps: IST (`Asia/Kolkata`) at display boundaries; UTC is used for storage.
- Numbers: Indian grouping, for example `12,34,567`.

See `DESIGN.md` for the data model, invariants, algorithms, and edge cases.
