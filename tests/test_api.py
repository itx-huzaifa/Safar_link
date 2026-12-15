"""Offline API boundary checks; live booking is exercised by scripts.verify_api."""

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from backend.app.api import HoldRequest, admin_access, lab_evidence, passenger_id


def test_admin_route_guard_rejects_bad_token(monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "expected-test-token")
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="wrong")
    try:
        admin_access(credentials)
    except HTTPException as error:
        assert error.status_code == 401
    else:
        raise AssertionError("invalid admin token was accepted")


def test_passenger_guard_rejects_missing_token(monkeypatch):
    monkeypatch.setenv("PASSENGER_API_TOKEN", "expected-test-token")
    try:
        passenger_id(None)
    except HTTPException as error:
        assert error.status_code == 401
    else:
        raise AssertionError("missing passenger token was accepted")


def test_hold_request_rejects_invalid_seat():
    try:
        HoldRequest(trip_id=1, seat_no=81)
    except ValidationError:
        return
    raise AssertionError("seat 81 passed API validation")


def test_lab_page_uses_saved_run_measurements():
    result = lab_evidence()
    assert "Recorded measurements" in result["label"]
    assert result["phase4"]["total_records"] == 821184
    assert result["phase8"]["status"] == "passed"
