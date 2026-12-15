"""Check invariants in the captured live Phase 8 run without touching databases."""

import json
from pathlib import Path


RESULTS = Path(__file__).resolve().parents[1] / "evidence/phase8/phase8_results.json"


def test_fragmentation_and_original_dataset_preserved():
    result = json.loads(RESULTS.read_text())
    assert result["status"] == "passed"
    assert result["before"]["total"] == result["after"]["total"] == 821184
    assert result["datasetPreserved"] and result["temporaryRecordsCleaned"]
    assert all(row["complete"] and row["disjoint"]
               for row in result["fragmentation_sql"]["horizontal"].values())
    assert all(row["complete"] for row in result["fragmentation_sql"]["vertical"].values())
    assert result["fragmentation_mongodb"]["allComplete"]
    assert result["fragmentation_mongodb"]["allDisjoint"]


def test_distributed_query_transactions_and_failover_evidence():
    result = json.loads(RESULTS.read_text())
    assert result["distributedQuery"]["allThreeShardsParticipated"]
    assert result["distributedQuery"]["allStrategiesReturnEquivalentJoinResults"]
    assert result["distributedTransactions"]["successfulCrossShardTransaction"]["allParticipantsCommitted"]
    assert result["distributedTransactions"]["controlledCommitFailure"]["atomicityVerified"]
    assert result["primaryFailover"]["postElectionWrite"].startswith("majority write succeeded")
    assert result["clusterRestoredHealthy"]
