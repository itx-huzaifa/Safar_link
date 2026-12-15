"""Generate deterministic, entirely synthetic artifacts; this module never connects to a DB."""

import argparse
from datetime import datetime, timedelta
from decimal import Decimal
from importlib.metadata import version
import json
from pathlib import Path
import random
import time
from uuid import NAMESPACE_URL, uuid5

from bson import Decimal128, json_util
from faker import Faker

from data_generation.common import COUNTS, DEFAULT_OUTPUT, REGIONS, TABLES, digest, line, save_json

AS_OF = datetime(2026, 1, 1)
START = datetime(2024, 9, 1, 6)
TERMINALS = (
    ("Thokar Niaz Baig", "Multan Road"), ("Band Road", "Band Road"), ("Kalma Chowk", "Ferozepur Road"),
    ("Faizabad", "Murree Road"), ("I-11", "I-11 Markaz"), ("G-9", "G-9 Markaz"),
    ("Sohrab Goth", "Super Highway"), ("Saddar", "Preedy Street"), ("Cantt", "Dr Daud Pota Road"),
)


def positive_group(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Group number must be a positive integer") from None
    if number <= 0:
        raise argparse.ArgumentTypeError("Group number must be a positive integer")
    return number


def stable_id(group: int, entity: str, number: int) -> str:
    return uuid5(NAMESPACE_URL, f"safarlink/phase4/v1/group/{group}/{entity}/{number}").hex


def passenger_for(index: int) -> int:
    """Exactly 48,000/120,000 bookings go to passengers 1..500; all others appear."""
    cycle, offset = divmod(index, 5)
    return (cycle * 2 + offset) % 500 + 1 if offset < 2 else (cycle * 3 + offset - 2) % 49_500 + 501


def generate(group: int, output: Path) -> dict:
    if group <= 0:
        raise ValueError("An explicit positive university group number is required")
    # Never overwrite even an incomplete artifact directory: use a new --output.
    output.mkdir(parents=True, exist_ok=False)
    began = time.perf_counter()
    rng = random.Random(group)
    fake = Faker("en_PK")
    fake.seed_instance(group)
    files = {}

    def write_sql(name, rows):
        path = output / (name + ".jsonl")
        count = 0
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            for row in rows:
                if len(row) != len(TABLES[name]):
                    raise ValueError(f"Wrong column count for {name}")
                stream.write(line(row))
                count += 1
        if count != COUNTS[name]:
            raise ValueError(f"Wrong generated count for {name}: {count}")
        files[path.name] = digest(path)
        print(f"Generated {name}: {count}", flush=True)

    def passengers():
        for number in range(1, 50_001):
            # .invalid is reserved; +999 is a deliberately non-routable synthetic
            # international prefix. Never manufacture potentially live contacts.
            yield (number, fake.name(), f"g{group}.p{number:05d}@safarlink.invalid",
                   f"+999{number:010d}", REGIONS[rng.randrange(3)], datetime(2024, 1, 1))

    write_sql("Passenger", passengers())
    write_sql("Bus", ((number, f"SYN-{group}-{number:03d}", f"Synthetic 40-seat coach {number:03d}",
                       "EXECUTIVE", REGIONS[(number - 1) % 3], "ACTIVE") for number in range(1, 121)))
    write_sql("Terminal", ((i + 1, f"SYN-T{i+1:02d}", f"{REGIONS[i//3]} {name}", REGIONS[i//3],
                            f"Synthetic terminal, {road}, {REGIONS[i//3]}")
                           for i, (name, road) in enumerate(TERMINALS)))
    routes, segments, durations, fares = [], [], {}, {}
    for index in range(15):
        owner = index % 3
        destination = (owner + 1 + (index // 3) % 2) % 3
        local = (index // 3) % 3
        start = owner * 3 + local + 1
        end = destination * 3 + local + 1
        path = [start]
        if index < 10:
            path.append(owner * 3 + (local + 1) % 3 + 1)
        path.extend([destination * 3 + (local + 2) % 3 + 1, end])
        routes.append((index + 1, f"SYN-R{index+1:02d}",
                       f"{REGIONS[owner]} to {REGIONS[destination]} service {index+1}", REGIONS[owner], "ACTIVE"))
        long_distance, long_minutes, fare = {
            frozenset((0, 1)): (385, 360, 2200),
            frozenset((0, 2)): (1210, 1080, 6500),
            frozenset((1, 2)): (1410, 1260, 7800),
        }[frozenset((owner, destination))]
        total = 0
        for sequence, (origin, target) in enumerate(zip(path, path[1:]), 1):
            intercity = (origin - 1) // 3 != (target - 1) // 3
            distance, minutes = (long_distance, long_minutes) if intercity else (12, 25)
            segments.append((index + 1, sequence, origin, target, Decimal(distance), minutes))
            total += minutes
        durations[index + 1] = total
        fares[index + 1] = Decimal(fare)
    write_sql("Route", routes)
    write_sql("Route_Segment", segments)
    trips = []
    for index in range(5000):
        bus = index % 120 + 1
        route = (bus - 1) % 15 + 1
        departure = START + timedelta(days=index // 12, hours=index % 12)
        trips.append((index + 1, route, bus, departure, departure + timedelta(minutes=durations[route]), "COMPLETED"))
    write_sql("Trip", trips)
    write_sql("Trip_Seat", ((trip[0], seat, f"{seat:02d}", "EXECUTIVE", fares[trip[1]])
                            for trip in trips for seat in range(1, 41)))
    bookings, payments, refunds = [], [], []
    for index in range(120_000):
        number = index + 1
        trip_index, position = divmod(index, 24)
        trip = trips[trip_index]
        confirmed = position < 18
        cancelled = 18 <= position < 22
        paid_cancel = cancelled and (trip_index * 4 + position - 18) % 10 < 3
        created = trip[3] - timedelta(days=7 if confirmed else 14)
        deadline = created + timedelta(minutes=15)
        confirmation = created + timedelta(minutes=3) if confirmed or paid_cancel else None
        cancellation = (created + timedelta(days=1) if paid_cancel else created + timedelta(minutes=5)) if cancelled else None
        released = None if confirmed else cancellation if cancelled else deadline
        status = "CONFIRMED" if confirmed else "CANCELLED" if cancelled else "EXPIRED"
        seat = position + 1 if confirmed else position - 17
        fare = fares[trip[1]]
        bookings.append((number, str(uuid5(NAMESPACE_URL, f"safarlink/g{group}/booking/{number}")),
                         passenger_for(index), trip[0], seat, fare, status, created, deadline,
                         confirmation, cancellation, released))
        provider = ("SANDBOX_JAZZCASH", "SANDBOX_EASYPAISA", "SANDBOX_CARD")[number % 3]
        payment_status = "SUCCEEDED" if confirmed or paid_cancel else "FAILED" if number % 2 else "CANCELLED"
        settled = created + timedelta(minutes=2)
        payments.append((number, number, "CHARGE", fare, payment_status, provider,
                         f"g{group}-charge-{number}", None if payment_status == "SUCCEEDED" else "SYNTHETIC_DECLINED",
                         created + timedelta(minutes=1), settled))
        if paid_cancel:
            refund_id = 120_001 + len(refunds)
            refunds.append((refund_id, number, "REFUND", fare, "SUCCEEDED", provider,
                            f"g{group}-refund-{number}", None,
                            cancellation + timedelta(minutes=5), cancellation + timedelta(minutes=6)))
    payments.extend(refunds)
    write_sql("Booking", bookings)
    write_sql("Payment", payments)

    def base(entity, ordinal, booking):
        trip = trips[booking[3] - 1]
        return {"_id": stable_id(group, entity, ordinal), "region": REGIONS[(trip[1] - 1) % 3],
                "schema_version": 1, "booking_id": booking[0]}

    def write_mongo(name, documents):
        path = output / (name + ".jsonl")
        count = 0
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            for document in documents:
                stream.write(json_util.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n")
                count += 1
        if count != COUNTS[name]:
            raise ValueError(f"Wrong generated count for {name}: {count}")
        files[path.name] = digest(path)
        print(f"Generated {name}: {count}", flush=True)

    # Include every hold observation, plus a stratified sample of 80,000 final
    # transitions. This is an observation archive, not a complete financial ledger.
    activity = [(i, i, "HOLD_CREATED", booking[7]) for i, booking in enumerate(bookings)]
    selected = {True: 0, False: 0}
    for index, booking in enumerate(bookings):
        hot = booking[2] <= 500
        limit = 32_000 if hot else 48_000
        if selected[hot] >= limit:
            continue
        kind, occurred = {"CONFIRMED": ("BOOKING_CONFIRMED", booking[9]),
                          "CANCELLED": ("BOOKING_CANCELLED", booking[10]),
                          "EXPIRED": ("HOLD_EXPIRED", booking[11])}[booking[6]]
        activity.append((len(activity), index, kind, occurred))
        selected[hot] += 1

    def observed(item):
        return item[3] + (timedelta(days=2) if item[0] % 4 == 0 else timedelta(seconds=1))

    activity.sort(key=lambda item: (observed(item), item[0]))

    def activities():
        for sequence, item in enumerate(activity):
            ordinal, index, kind, occurred = item
            booking = bookings[index]
            doc = base("Booking_Activity", ordinal, booking)
            doc.update(source="SQL_SERVER", source_version="0000000000000000", occurred_at=occurred,
                       activity_type=kind, actor={"type": "PASSENGER", "reference": f"passenger:{booking[2]}"},
                       details={"channel": "WEB" if ordinal % 3 else "API", "seat_no": booking[4],
                                "context": {"observed_at": observed(item), "delivery_sequence": sequence,
                                            "snapshot": "final SQL row version is bound at load time"}})
            yield doc
    write_mongo("Booking_Activity", activities())

    # 80,000 distinct operations (including all refunds), then 20,000 redeliveries.
    observed_payments = [payments[i * 120_000 // 74_000] for i in range(74_000)] + refunds

    def payment_events():
        for ordinal in range(100_000):
            original = ordinal if ordinal < 80_000 else ordinal - 80_000
            payment = observed_payments[original]
            booking = bookings[payment[1] - 1]
            occurred = payment[9]
            metadata = {"observed_at": occurred + timedelta(seconds=1 if ordinal < 80_000 else 3600),
                        "delivery_id": stable_id(group, "delivery", ordinal)}
            if ordinal >= 80_000:
                metadata["duplicate_of"] = stable_id(group, "Payment_Event", original)
            doc = base("Payment_Event", ordinal, booking)
            doc.update(source="SQL_SERVER", source_version="0000000000000000", occurred_at=occurred,
                       payment_id=payment[0], operation_kind=payment[2], status=payment[4],
                       amount=Decimal128(payment[3].quantize(Decimal("0.01"))), currency="PKR",
                       gateway={"provider": payment[5], "event_id": payment[6], "response_code": "00" if payment[4] == "SUCCEEDED" else "DECLINED",
                                "metadata": metadata})
            yield doc
    write_mongo("Payment_Event", payment_events())

    def reviews():
        descriptions = ("Comfortable synthetic journey; staff handled boarding well.",
                        "Clean coach and clear terminal announcements.",
                        "Departure was delayed; seat comfort was satisfactory.")
        ordinal = 0
        for trip_index, trip in enumerate(trips):
            for position in (0, 4, 8, 12):
                booking = bookings[trip_index * 24 + position]
                rating = rng.randint(2, 5)
                doc = base("Passenger_Review", ordinal, booking)
                doc.update(source="PASSENGER", passenger_id=booking[2], trip_id=trip[0],
                           created_at=trip[4] + timedelta(days=1), revision=1, rating=rating,
                           text=descriptions[rng.randrange(len(descriptions))],
                           tags=["COMFORTABLE"] if rating >= 4 else ["DELAYED"],
                           aspects={"comfort": rating, "cleanliness": rng.randint(2, 5)},
                           moderation={"status": "PUBLISHED"})
                ordinal += 1
                yield doc
    write_mongo("Passenger_Review", reviews())
    manifest = {"format_version": 1, "group_number": group, "faker_version": version("Faker"),
                "locale": "en_PK", "as_of_utc": AS_OF.isoformat(), "counts": COUNTS,
                "total": sum(COUNTS.values()), "sha256": files,
                "generation_seconds": time.perf_counter() - began,
                "artifact_bytes": sum((output / name).stat().st_size for name in files),
                "contact_policy": "synthetic Pakistani names; .invalid emails and non-routable +999 phones"}
    save_json(output / "manifest.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group-number", type=positive_group, required=True, help="Actual university group number; never defaulted")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    result = generate(args.group_number, args.output)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
