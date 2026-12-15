"""Focused checks for the captured Phase 7 run (no live DB connection)."""

import json
from pathlib import Path
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence" / "phase7"


def result():
    return json.loads((EVIDENCE / "phase7_results.json").read_text())


def test_acid_and_schedule_results_are_consistent():
    run = result()
    acid = run["4_1_acid"]
    assert acid["constraint_violation"]["sql_error"] == 547
    assert acid["constraint_violation"]["transaction_rolled_back"] is True
    assert acid["after_failed_transaction"] == [11, 21]
    assert acid["savepoint_after_commit"] == [12, 21]
    schedules = run["4_2_schedules"]
    assert len(schedules["transactions"]) == 4
    assert all(len(operations) >= 3 for operations in schedules["transactions"].values())
    assert schedules["nonserializable"] is True
    assert schedules["view_serializable"] is False


def test_concurrency_anomalies_and_prevention_were_observed():
    c = result()["4_3_concurrency"]
    assert c["lost_update"]["both_read"] == [0, 0]
    assert c["lost_update"]["final"] != c["lost_update"]["expected_if_both_increments_preserved"]
    assert c["lost_update_prevention"]["final"] == c["lost_update_prevention"]["expected"]
    assert c["dirty_read"]["read_uncommitted_value"] == 999
    assert c["dirty_read_prevention"]["read_committed_value"] == 2
    assert c["non_repeatable_read"]["first"] != c["non_repeatable_read"]["second"]
    assert c["non_repeatable_prevention"]["first"] == c["non_repeatable_prevention"]["reread"]
    assert c["phantom_read"]["first_count"] != c["phantom_read"]["second_count"]
    assert c["phantom_prevention"]["first_count"] == c["phantom_prevention"]["reread_before_writer_commit"]
    assert all(round_["aborts"] == 0 for round_ in c["isolation_cost"]["READ COMMITTED"]["rounds"])
    assert all(round_["aborts"] > 0 for round_ in c["isolation_cost"]["SERIALIZABLE"]["rounds"])


def test_deadlock_graph_and_ordering_evidence_exist():
    run = result()["4_4_deadlock"]
    assert run["detected_deadlock_error"] == 1205
    assert run["sql_server_system_health_deadlock_graph_captured"] is True
    assert run["consistent_order"]["final_sum"] == run["consistent_order"]["expected"]
    assert run["wait_die_simulation"]["decision"] == "abort T2; no SQL locks were changed by this simulation"
    graph = ET.parse(EVIDENCE / "deadlock_graph.xml").getroot()
    assert graph.attrib.get("name") == "xml_deadlock_report"


def test_full_log_restore_and_original_dataset_preservation():
    run = result()
    recovery = run["4_5_recovery"]
    assert recovery["crash_recovery_analysis"]["restored_final_values"] == [15, 22]
    assert recovery["crash_recovery_analysis"]["log_rows_restored"] == 5
    restore = recovery["backup_restore"]
    assert restore["rpo_target_met"] and restore["rto_target_met"]
    assert restore["restore_elapsed_ms"] > 0
    assert (EVIDENCE / "full_backup.bak").stat().st_size > 0
    assert (EVIDENCE / "log_backup.trn").stat().st_size > 0
    assert run["application_dataset_unchanged"] is True
    assert run["dataset_rows_changed"] == 0
    assert run["application_dataset_before"]["total"] == 821184
    assert run["application_dataset_after"] == run["application_dataset_before"]
