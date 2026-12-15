# Passenger demo trips

The booking dataset contains historical trips, so the passenger search had no
upcoming inventory. `scripts/seed_demo_trips.py` adds twelve scheduled trips
for tomorrow through seven days ahead. It reuses active routes, buses and each
bus's existing seat template. It only inserts `Trip` and `Trip_Seat` rows; it
does not rewrite benchmark rows. The fixed route/departure pair is the
idempotency key. Run it again on the same date to confirm it creates no more
rows.

```bash
python -m scripts.seed_demo_trips
python -m scripts.verify_demo_trips
```

The verification launches a temporary local FastAPI process, searches for one
seeded trip, holds and confirms an available seat, verifies its booking and
payment events in MongoDB, cancels it, and removes the temporary booking,
payments, outbox rows and MongoDB events. The seeded trips and their seats stay
available afterward.

## Search combinations for the UI

Use the following exact origin, destination and departure-date values in the
passenger trip search for the seed run captured on 2026-12-15. The departure
timestamps are stored in UTC at 12:00 and appear at 17:00 Pakistan Standard
Time. For later seed runs, use the live dates in
`evidence/phase11/demo_trips.json`.

| Origin | Destination | Departure date |
|---|---|---|
| Lahore Thokar Niaz Baig | Islamabad Faizabad | 2026-12-16 |
| Islamabad Faizabad | Karachi Sohrab Goth | 2026-12-16 |
| Karachi Sohrab Goth | Lahore Thokar Niaz Baig | 2026-12-17 |
| Lahore Band Road | Karachi Saddar | 2026-12-17 |
| Islamabad I-11 | Lahore Band Road | 2026-12-18 |
| Karachi Saddar | Islamabad I-11 | 2026-12-18 |
| Lahore Kalma Chowk | Islamabad G-9 | 2026-12-19 |
| Islamabad G-9 | Karachi Cantt | 2026-12-19 |
| Karachi Cantt | Lahore Kalma Chowk | 2026-12-20 |
| Lahore Thokar Niaz Baig | Karachi Sohrab Goth | 2026-12-21 |
| Islamabad Faizabad | Lahore Thokar Niaz Baig | 2026-12-22 |
| Karachi Sohrab Goth | Islamabad Faizabad | 2026-12-22 |

There are 40 copied seats per trip. The fares are copied from each selected
bus's existing seat manifest (PKR 2,200, 6,500 or 7,800 in this run). Actual
seed and passenger API verification outputs are in `evidence/phase11/`.

At seed time, the SQL benchmark entity counts matched their original targets.
`Booking_Activity` was already at 200,002 (two above the Phase 4 target of
200,000); read-only checks showed both extra events refer to existing SQL
bookings. They were preserved. The seed added 12 trips and 480 seat rows only;
the subsequent temporary booking/refund test left counts unchanged.
