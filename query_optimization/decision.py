"""Evaluate the measured trade-off with an explicitly sourced case-study ratio."""

import argparse
import json
from pathlib import Path

from data_generation.common import save_json
from query_optimization.measure import timestamp
from scripts.infra_common import ROOT


def evaluate(profile, tradeoff):
    reads, writes = profile["read_requests"], profile["write_row_updates"]
    if not isinstance(reads,(int,float)) or not isinstance(writes,(int,float)) or reads<0 or writes<0 or reads+writes==0:
        raise ValueError("Provide nonnegative, nonempty read/write quantities")
    if not profile.get("ratio_source", "").strip() or not profile.get("unit_interpretation", "").strip():
        raise ValueError("Document the original ratio source and its mapping to measured operation units")
    cost=tradeoff['cost_model']
    savings=reads*cost['read_saving_ms']-writes*cost['extra_write_ms_per_row']
    return {'captured_at':timestamp(),'profile':profile,'cost_model':cost,
            'net_saved_ms_per_profile_cycle':savings,
            'decision':'retain_for_this_profile' if savings>0 else 'reject_for_this_profile',
            'limits':'Proxy cost model uses measured latest-20 reads and batch-amortized status row updates; it is not a production throughput guarantee.'}


def evaluate_operation_profile(profile, tradeoff):
    """Do not substitute trip-search traffic for the measured history query."""
    searches=profile['trip_search_requests_per_second']
    attempts=profile['seat_hold_attempts_per_second']
    history=profile['retention_assumption']['credited_history_requests_per_second']
    proxy_updates=profile['sensitivity_scenario']['status_row_updates_per_second']
    if searches<=0 or attempts<=0 or history!=0 or proxy_updates<0 or not profile.get('source'):
        raise ValueError('This conservative peak-profile decision requires explicit sourced rates and zero credited unspecified history demand')
    cost=tradeoff['cost_model']
    read_gain=cost['read_saving_ms']; extra_update=cost['extra_write_ms_per_row']
    if read_gain<=0 or extra_update<=0:
        raise ValueError('The recorded read-benefit/write-penalty experiment is required')
    threshold=extra_update/read_gain
    return {
        'captured_at':timestamp(),'profile':profile,
        'operation_ratio':{'reads_per_write_attempt':searches/attempts,
                           'read_percent':100*searches/(searches+attempts),
                           'write_attempt_percent':100*attempts/(searches+attempts),
                           'used_as_history_read_to_status_update_ratio':False},
        'measured_cost_model':{key:value for key,value in cost.items() if key!='ratio_source'},
        'general_break_even':{
            'formula':f'H * {read_gain:.14g} > U * {extra_update:.14g} + I * delta_insert_cost_ms',
            'H':'Additional passenger-history requests/sec; unspecified',
            'U':'Qualifying status/timestamp row updates/sec; unspecified',
            'I':'Successful hold INSERTs/sec, at most 150 for the specified stream; unspecified',
            'delta_insert_cost_ms':'Not measured; cannot be inferred from the update batch',
            'history_reads_per_status_update_ignoring_unmeasured_insert_cost':threshold},
        'update_only_sensitivity':{
            'assumed_status_row_updates_per_second':proxy_updates,
            'extra_update_ms_per_second':proxy_updates*extra_update,
            'required_history_requests_per_second':proxy_updates*threshold,
            'required_history_requests_per_minute':60*proxy_updates*threshold,
            'scenario_is_actual_hold_insert_cost':False},
        'credited_measured_history_read_saving_ms_per_second':history*read_gain,
        'decision':'reject_live_peak_deployment_limit_to_demand_validated_history_reporting',
        'installed':False,
        'reason':'The measured history-read benefit has no documented request rate in the two-operation proposal. Trip searches do not establish demand for this passenger-leading key; successful hold INSERTs and later lifecycle updates maintain it. Measured updates are substantially slower and storage increases. Keep it off the live peak path; reconsider only with history demand and actual insert/transition costs.',
        'limits':'No production net-savings or hold TPS is inferred. The 150-update calculation is a labelled sensitivity scenario, not a measured write rate or insert benchmark.'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',type=Path,required=True,help='Sourced matching-unit profile or documented operation_level_workload profile')
    parser.add_argument('--measurements',type=Path,default=ROOT/'evidence/phase6_experiments/write_tradeoff/write_tradeoff.json')
    parser.add_argument('--output',type=Path,default=ROOT/'evidence/phase6_index_decision.json')
    args=parser.parse_args()
    profile=json.loads(args.profile.read_text()); measurements=json.loads(args.measurements.read_text())
    result=evaluate_operation_profile(profile,measurements) if profile.get('profile_type')=='operation_level_workload' else evaluate(profile,measurements)
    save_json(args.output,result)
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    main()
