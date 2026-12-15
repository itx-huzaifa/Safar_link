"""Offline checks for required seeds, allocation skew, typed artifacts and safe reuse."""

import argparse
from collections import Counter
from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock, Mock

from bson import json_util
import pytest

from data_generation.common import COUNTS, batches, checked_manifest, line, read_sql, save_json
from data_generation.generate import generate, passenger_for, positive_group, stable_id
from data_generation.load import documents, sql_fingerprint


@pytest.mark.parametrize("value", ["0", "-1", "Group 3", ""])
def test_group_seed_must_be_explicit_positive_integer(value):
    with pytest.raises(argparse.ArgumentTypeError):
        positive_group(value)


def test_missing_group_is_rejected_by_cli(monkeypatch):
    from data_generation.generate import main
    monkeypatch.setattr("sys.argv", ["generate"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


def test_target_sum_and_business_key_skew():
    assert sum(COUNTS.values()) == 821_184
    counts = Counter(passenger_for(index) for index in range(COUNTS["Booking"]))
    assert set(counts) == set(range(1, 50_001))
    assert sum(count for _, count in counts.most_common(500)) == 48_000
    assert min(counts.values()) >= 1


def test_observation_identifiers_are_stable_and_group_specific():
    # Explicit unit-test values only; the production CLI has no seed default.
    assert stable_id(3, "Payment_Event", 42) == stable_id(3, "Payment_Event", 42)
    assert len({stable_id(group, "Payment_Event", number) for group in (3, 4) for number in range(100)}) == 200


def test_generator_preserves_existing_artifacts(tmp_path):
    marker = tmp_path / "precious.json"
    marker.write_text("keep")
    with pytest.raises(FileExistsError):
        generate(3, tmp_path)
    assert marker.read_text() == "keep"


def test_artifact_mutation_is_detected_before_loading(tmp_path):
    (tmp_path / "Passenger.jsonl").write_text("tampered\n")
    save_json(tmp_path / "manifest.json", {"format_version": 1, "counts": COUNTS,
                                          "sha256": {name + ".jsonl": "0" * 64 for name in COUNTS}})
    with pytest.raises(ValueError, match="hash mismatch"):
        checked_manifest(tmp_path)


def test_batching_has_no_missing_or_duplicate_tail():
    assert list(batches(range(7), 3)) == [[0, 1, 2], [3, 4, 5], [6]]
    assert list(batches([], 1000)) == []


def test_sql_artifacts_preserve_decimal_and_datetime_types(tmp_path):
    row = [1, 1, "CHARGE", Decimal("2200.50"), "SUCCEEDED", "SANDBOX", "id", None,
           datetime(2025, 1, 1), datetime(2025, 1, 1, 0, 1)]
    path = tmp_path / "Payment.jsonl"
    path.write_text(line(row))
    assert list(read_sql(path, "Payment")) == [tuple(row)]


def test_sql_hash_normalizes_uuid_case_like_sqlserver(tmp_path):
    row = [1, "ABCDEF00-0000-0000-0000-000000000000", 1, 1, 1, Decimal("1.00"), "EXPIRED",
           datetime(2025, 1, 1), datetime(2025, 1, 2), None, None, datetime(2025, 1, 2)]
    cursor = Mock()
    cursor.fetchmany.side_effect = [[tuple(row)], []]
    result = sql_fingerprint(cursor, "Booking")
    import hashlib
    row[1] = row[1].lower()
    assert result == {"count": 1, "sha256": hashlib.sha256(line(row).encode()).hexdigest()}


def test_mongo_source_version_binds_to_corresponding_sql_record(tmp_path):
    path = tmp_path / "event.jsonl"
    path.write_text(json_util.dumps({"payment_id": 7, "booking_id": 2, "source_version": "0" * 16}) + "\n")
    document = next(documents(path, "Payment_Event", {2: "a" * 16}, {7: "b" * 16}))
    assert document["source_version"] == "b" * 16


def test_loader_refuses_unowned_sql_rows_before_any_insert(tmp_path, monkeypatch):
    from data_generation import load as loader
    connection, client, cursor = MagicMock(), MagicMock(), MagicMock()
    connection.cursor.return_value = cursor
    cursor.fetchone.side_effect = [(0,), (1,)]  # lock granted; Passenger has a row
    context = MagicMock()
    context.__enter__.return_value = connection
    mongo_context = MagicMock()
    mongo_context.__enter__.return_value = client
    monkeypatch.setattr(loader, "sqlserver_connection", lambda **kwargs: context)
    monkeypatch.setattr(loader, "mongo_client", lambda: mongo_context)
    monkeypatch.setattr(loader, "read_marker", lambda cursor: None)
    monkeypatch.setattr(loader, "checked_manifest", lambda directory: {"group_number": 3, "sha256": {}})
    monkeypatch.setattr(loader, "application_database", lambda: "unit_test_only")
    with pytest.raises(ValueError, match="unowned nonempty SQL table"):
        loader.load(tmp_path, tmp_path / "evidence.json")
    assert all("INSERT INTO" not in call.args[0] for call in cursor.execute.call_args_list)
    connection.commit.assert_not_called()


def test_loader_refuses_another_group_manifest_before_mutation(tmp_path, monkeypatch):
    from data_generation import load as loader
    connection, client, cursor = MagicMock(), MagicMock(), MagicMock()
    connection.cursor.return_value = cursor
    cursor.fetchone.return_value = (0,)
    context, mongo_context = MagicMock(), MagicMock()
    context.__enter__.return_value = connection
    mongo_context.__enter__.return_value = client
    monkeypatch.setattr(loader, "sqlserver_connection", lambda **kwargs: context)
    monkeypatch.setattr(loader, "mongo_client", lambda: mongo_context)
    monkeypatch.setattr(loader, "read_marker", lambda cursor: {"group_number": 99, "fingerprint": "different"})
    monkeypatch.setattr(loader, "checked_manifest", lambda directory: {"group_number": 3, "sha256": {}})
    monkeypatch.setattr(loader, "application_database", lambda: "unit_test_only")
    with pytest.raises(ValueError, match="different dataset"):
        loader.load(tmp_path, tmp_path / "evidence.json")
    connection.commit.assert_not_called()
