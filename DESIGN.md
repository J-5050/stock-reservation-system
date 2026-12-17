# Stock Reservation Module — Design Note

## Data model
- `inventory(sku, available_qty, reserved_qty, sold_qty, version)`: stock bucket for one sellable SKU/size combination. Invariants: `available_qty >= 0`, `reserved_qty >= 0`, and `available_qty + reserved_qty + sold_qty` is conserved on reserve, confirm, and release operations.
- `reservations(id, order_id, sku, quantity, status, expires_at, created_at, confirmed_at)`: immutable request intent after creation. Status is `ACTIVE`, `CONFIRMED`, or `RELEASED`. `order_id + sku` is unique so retries are idempotent.

## Key algorithms
- Every stock-changing operation starts a SQLite `BEGIN IMMEDIATE` transaction, validates state and limits, and updates both inventory and reservation atomically. SQLite's write lock serializes concurrent processes/threads, preventing lost updates and overselling.
- Reserve: reject non-positive quantities or exhausted stock; atomically move quantity from `available_qty` to `reserved_qty` and insert an active reservation with an IST-aware UTC storage timestamp plus expiry.
- Confirm: active reservation decrements `reserved_qty` and increments `sold_qty`; expired reservations cannot be confirmed.
- Release: active reservation decrements `reserved_qty` and increments `available_qty`; stale release is idempotent.
- Sweeper: `release_expired(now)` finds all active reservations whose expiry is at or before now, and atomically releases each one. A periodic thread runs the same database method, and the state is also refreshed before reservation attempts.

## Concurrency and edge cases
- A second concurrent transaction waits on the SQLite write lock, then sees the latest stock. If insufficient stock remains, it receives `InsufficientStockError` rather than overselling.
- Retried reserve calls with the same order/SKU return the existing active reservation. A mismatched quantity for the same key is rejected.
- Confirmed and released reservations are terminal and cannot be changed.
- Expired reservations are released on demand and by the background sweeper; all timestamps are stored as UTC ISO-8601 and interpreted as IST at display/API boundaries.
- SQLite uses a bounded busy timeout and `synchronous=NORMAL`. For multiple application hosts, SQLite should be replaced by a database with row locks or serializable transactions.

## India locale
- Currency uses `₹` plus Indian lakh/crore grouping (for example, `₹12,34,567.89`).
- Dates use `DD/MM/YYYY`; timestamps include IST (`Asia/Kolkata`, `IST`) when formatted.
- Numeric stock/report values use Indian grouping so large counts remain readable.
