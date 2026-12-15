"""SafarLink operation mix: 40 trip searches for every 3 seat-hold attempts."""

from __future__ import annotations

import json
import os
from pathlib import Path

from locust import HttpUser, constant_pacing, events, task

from backend.app.database import load_environment, required_setting

load_environment()
OUTCOMES = {"search_200": 0, "search_unexpected": 0,
            "hold_created_201": 0, "hold_expected_conflict_409": 0, "hold_unexpected": 0}


@events.test_start.add_listener
def reset_outcomes(environment, **kwargs):
    for key in OUTCOMES:
        OUTCOMES[key] = 0


@events.test_stop.add_listener
def save_outcomes(environment, **kwargs):
    output = os.environ.get("SAFARLINK_LOAD_OUTCOMES_FILE")
    if not output:
        return
    stats = environment.stats.total
    Path(output).write_text(json.dumps({
        "responses": OUTCOMES,
        "locust_requests": stats.num_requests,
        "locust_failures": stats.num_failures,
        "mean_latency_ms": stats.avg_response_time,
        "median_latency_ms": stats.median_response_time,
        "p95_latency_ms": stats.get_response_time_percentile(0.95),
        "max_latency_ms": stats.max_response_time,
        "locust_achieved_rps": stats.total_rps,
    }, indent=2) + "\n")


class SafarLinkOperations(HttpUser):
    # One operation cycle per second, bounded by response time.
    wait_time = constant_pacing(1)

    def on_start(self):
        token = required_setting("PASSENGER_API_TOKEN")
        self.client.headers.update({"Authorization": f"Bearer {token}"})
        self.trip_id = int(os.environ["SAFARLINK_LOAD_TRIP_ID"])
        self.seat_no = int(os.environ["SAFARLINK_LOAD_SEAT_NO"])
        self.origin = os.environ["SAFARLINK_LOAD_ORIGIN"]
        self.destination = os.environ["SAFARLINK_LOAD_DESTINATION"]
        self.departure_date = os.environ["SAFARLINK_LOAD_DATE"]

    @task(40)
    def search_trips(self):
        with self.client.get("/api/passenger/trips/search", params={
            "origin": self.origin,
            "destination": self.destination,
            "departure_date": self.departure_date,
        }, name="trip_search", catch_response=True) as response:
            if response.status_code == 200:
                OUTCOMES["search_200"] += 1
                response.success()
            else:
                OUTCOMES["search_unexpected"] += 1
                response.failure(f"unexpected_status_{response.status_code}")

    @task(3)
    def hold_seat(self):
        with self.client.post("/api/passenger/bookings/hold", json={
            "trip_id": self.trip_id,
            "seat_no": self.seat_no,
            "hold_minutes": 15,
        }, name="seat_hold", catch_response=True) as response:
            if response.status_code == 201:
                OUTCOMES["hold_created_201"] += 1
                response.success()
            elif response.status_code == 409:
                # One request wins; the repeat attempts are expected seat contention.
                OUTCOMES["hold_expected_conflict_409"] += 1
                response.success()
            else:
                OUTCOMES["hold_unexpected"] += 1
                response.failure(f"unexpected_status_{response.status_code}")
