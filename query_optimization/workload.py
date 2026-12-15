"""Seven-run, two-by-two rewrite/index comparisons against the original dataset."""

import argparse
import json
from pathlib import Path

from backend.app.database import sqlserver_connection
from data_generation.common import save_json
from query_optimization import indexes
from query_optimization.measure import equivalent, measure_pair, percentage_change, timestamp
from scripts.infra_common import ROOT
from scripts.initialize_schema import application_database


def run(output: Path, repeats=7):
    if repeats < 5:
        raise ValueError("At least five repetitions are required")
    output.mkdir(parents=True, exist_ok=True)
    result = {"captured_at": timestamp(), "repeats_per_variant": repeats, "queries": {},
              "conditions": {"cache": "one unrecorded warm-up per variant; no cache flush",
                             "client_wall_scope": "driver execution, result transfer and deterministic fingerprinting; not API latency or exclusive engine time",
                             "plan_capture": "separate actual-plan execution excluded from timing medians",
                             "ordering": "baseline/rewrite alternate order each round within each index state",
                             "index_states": "18 correctness indexes only, then query-specific candidate bundle",
                             "shared_host": "unrelated containers/workloads continue; no exclusive benchmark isolation claimed",
                             "statistics": "normal automatic statistics; newly built indexes obtain their own statistics"},
              "status": "running"}
    with sqlserver_connection(database=application_database(), autocommit=True, timeout=180) as connection:
        cursor = connection.cursor()
        cursor.execute(indexes.SETTINGS)
        indexes.validate_inventory(cursor)
        initially_retained = indexes.retained_keys()
        try:
            indexes.drop(cursor, initially_retained)
            result["baseline_indexes"] = indexes.catalog(cursor)
            if len(result["baseline_indexes"]) != 18:
                raise ValueError("Baseline must have exactly the original eighteen correctness indexes")
            for query in ("q1", "q2", "q3", "q4", "q5"):
                variants = {"baseline": (ROOT / "query_optimization/sql" / (query + "_baseline.sql")).read_text(),
                            "rewrite": (ROOT / "query_optimization/sql" / (query + "_rewrite.sql")).read_text()}
                no_index = measure_pair(connection, variants, output / query / "correctness_only", repeats=repeats)
                if not equivalent(no_index["baseline"]["plan_capture"], no_index["rewrite"]["plan_capture"]):
                    raise ValueError(f"Non-index rewrite changed results: {query}")
                indexes.create(cursor, indexes.QUERY_INDEXES[query])
                indexed = measure_pair(connection, {"index_only": variants["baseline"], "combined": variants["rewrite"]},
                                       output / query / "with_candidates", repeats=repeats)
                for name in indexed:
                    if not equivalent(no_index["baseline"]["plan_capture"], indexed[name]["plan_capture"]):
                        raise ValueError(f"Index variant changed results: {query}/{name}")
                baseline = no_index["baseline"]["summary"]
                stages = {**no_index, **indexed}
                comparison = {}
                for name, stage in stages.items():
                    comparison[name] = {**stage["summary"],
                        "wall_improvement_percent": percentage_change(baseline["median_client_wall_ms"], stage["summary"]["median_client_wall_ms"]),
                        "server_elapsed_improvement_percent": percentage_change(baseline["median_server_elapsed_ms"], stage["summary"]["median_server_elapsed_ms"]) if stage["summary"]["median_server_elapsed_ms"]>0 else None,
                        "server_elapsed_below_ms_resolution": stage["summary"]["median_server_elapsed_ms"]==0,
                        "logical_read_reduction_percent": percentage_change(baseline["median_logical_reads"], stage["summary"]["median_logical_reads"])}
                result["queries"][query] = {"candidate_keys": indexes.QUERY_INDEXES[query], "equivalent_all_variants": True,
                                            "comparison": comparison,
                                            "result": no_index["baseline"]["plan_capture"]["result_sets"],
                                            "raw_evidence": [str(output / query / state / "measurements.json")
                                                             for state in ("correctness_only", "with_candidates")]}
                # Collect real page-level index metadata while candidates exist.
                from query_optimization.structure import describe_indexes
                result["queries"][query]["index_structure"] = describe_indexes(cursor, indexes.QUERY_INDEXES[query])
                indexes.drop(cursor, indexes.QUERY_INDEXES[query])
                save_json(output / "workload.json", result)
                print(f"{query}: equivalent results; baseline {baseline['median_logical_reads']} reads / {baseline['median_client_wall_ms']:.3f} ms; "
                      f"combined {comparison['combined']['median_logical_reads']} reads / {comparison['combined']['median_client_wall_ms']:.3f} ms", flush=True)
        finally:
            indexes.drop(cursor, list(indexes.DEFINITIONS))
            indexes.create(cursor, initially_retained)
    result["status"] = "passed"
    save_json(output / "workload.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "evidence/phase6")
    parser.add_argument("--repeats", type=int, default=7)
    args = parser.parse_args()
    try:
        run(args.output, args.repeats)
    except Exception as error:
        save_json(args.output / "workload_failure.json", {"status": "failed", "error_type": type(error).__name__})
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
