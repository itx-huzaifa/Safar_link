"""Measurement correctness and safety guards; synthetic unit values are not benchmarks."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest

from query_optimization.indexes import drop
from query_optimization.lab import cleanup
from query_optimization.decision import evaluate
from query_optimization.measure import equivalent, fingerprint, parse_messages, parse_plan, percentage_change, summarize
from scripts.infra_common import ROOT


def test_statistics_parser_separates_compile_time_and_collects_all_execution_messages():
    data=parse_messages(["SQL Server parse and compile time: CPU time = 500 ms, elapsed time = 700 ms.",
        "Table 'Booking'. Scan count 1, logical reads 12, physical reads 0, read-ahead reads 0.",
        "Table 'Payment'. Scan count 1, logical reads 8, physical reads 0, read-ahead reads 0.",
        "SQL Server Execution Times:\n CPU time = 3 ms, elapsed time = 4 ms.",
        "SQL Server Execution Times:\n CPU time = 0 ms, elapsed time = 0 ms."])
    assert (data['logical_reads'],data['cpu_ms'],data['server_elapsed_ms'])==(20,3,4)


def test_fingerprint_handles_uuid_and_equivalent_decimal_scale():
    uid=UUID('00000000-0000-0000-0000-000000000003')
    when=datetime(2025,1,1)
    assert fingerprint([(uid,Decimal('500.00'),when,None)])==fingerprint([(str(uid),Decimal('500.0000'),when,None)])
    assert fingerprint([(uid,500,when,None)])!=fingerprint([(uid,501,when,None)])


def test_equivalence_checks_digest_and_count_not_just_the_count():
    first={'result_sets':[{'row_count':20,'sha256':'a'}]}
    assert equivalent(first,first)
    assert not equivalent(first,{'result_sets':[{'row_count':20,'sha256':'b'}]})


def test_medians_resist_single_outlier_and_zero_percentages_are_not_invented():
    samples=[dict(client_wall_ms=value,server_elapsed_ms=value,cpu_ms=value,logical_reads=100,physical_reads=0) for value in (1,2,3,4,5,6,10000)]
    assert summarize(samples)['median_client_wall_ms']==4
    assert percentage_change(0,0) is None
    assert percentage_change(100,125)==-25


def test_parse_real_saved_plan_has_runtime_rows_and_access_paths():
    path=ROOT/'evidence/phase6_workload/q4/with_candidates/combined.sqlplan'
    if not path.exists(): pytest.skip('Run the Phase 6 workload to capture the genuine plan first')
    parsed=parse_plan(path.read_text())
    operators=[op for stmt in parsed['statements'] for op in stmt['operators']]
    assert operators and any(op['actual_rows'] is not None and op['actual_rows']>0 for op in operators)
    assert any(op['objects'] for op in operators)


def test_constraint_index_cannot_be_dropped_by_experiment_helper():
    cursor=Mock(); cursor.fetchone.return_value=(True,False,True)
    with pytest.raises(ValueError,match='unique/constraint'): drop(cursor,['booking_trip'])
    assert all('DROP INDEX' not in call.args[0] for call in cursor.execute.call_args_list)


def test_unowned_schema_cleanup_refuses_before_drop():
    cursor=Mock(); cursor.fetchone.side_effect=[None,(7,)]
    with pytest.raises(ValueError,match='unowned'): cleanup(cursor)
    assert all('DROP ' not in call.args[0] for call in cursor.execute.call_args_list)


@pytest.mark.parametrize('source,expected',[('',None),('synthetic unit test, not a case-study ratio','reject_for_this_profile')])
def test_retention_model_requires_a_source_and_uses_matching_units(source,expected):
    profile={'read_requests':1,'write_row_updates':20,'ratio_source':source,'unit_interpretation':'synthetic unit test operations only'}
    measurements={'cost_model':{'read_saving_ms':10,'extra_write_ms_per_row':1}}
    if expected is None:
        with pytest.raises(ValueError,match='source'): evaluate(profile,measurements)
    else:
        assert evaluate(profile,measurements)['decision']==expected
