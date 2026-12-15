"""Actual plans and driver-captured STATISTICS IO/TIME, without cache flushing."""

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import time
import xml.etree.ElementTree as ET
from uuid import UUID

from data_generation.common import save_json

NS = {"s": "http://schemas.microsoft.com/sqlserver/2004/07/showplan"}
IO = re.compile(r"Table '([^']+)'.*?logical reads (\d+).*?physical reads (\d+).*?read-ahead reads (\d+)")
EXECUTION = re.compile(r"SQL Server Execution Times:\s*CPU time = (\d+) ms,\s*elapsed time = (\d+) ms")


def canonical(value):
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, datetime):
        return value.isoformat(timespec="milliseconds")
    if isinstance(value, bytes):
        return value.hex()
    return value


def fingerprint(rows):
    result = hashlib.sha256()
    for row in rows:
        result.update((json.dumps([canonical(value) for value in row], ensure_ascii=False, separators=(",", ":")) + "\n").encode())
    return result.hexdigest()


def parse_messages(messages):
    tables = []
    times = []
    for message in messages:
        for match in IO.finditer(message):
            tables.append({"table": match[1], "logical_reads": int(match[2]),
                           "physical_reads": int(match[3]), "read_ahead_reads": int(match[4])})
        times.extend((int(match[1]), int(match[2])) for match in EXECUTION.finditer(message))
    return {"logical_reads": sum(item["logical_reads"] for item in tables),
            "physical_reads": sum(item["physical_reads"] for item in tables),
            "cpu_ms": sum(cpu for cpu, _ in times), "server_elapsed_ms": sum(elapsed for _, elapsed in times),
            "table_io": tables,
            "raw_messages": [message for message in messages if "logical reads" in message or "Execution Times:" in message or "parse and compile" in message]}


def parse_plan(xml):
    root = ET.fromstring(xml)
    statements = []
    for statement in root.findall(".//s:StmtSimple", NS):
        plan = statement.find("s:QueryPlan", NS)
        if plan is None:
            continue
        operators = []
        def direct_relops(element):
            for child in element:
                if child.tag == '{'+NS['s']+'}RelOp':
                    yield child
                else:
                    yield from direct_relops(child)
        for op in plan.findall(".//s:RelOp", NS):
            counters = op.findall("s:RunTimeInformation/s:RunTimeCountersPerThread", NS)
            estimate = float(op.get("EstimateRows", "0"))
            executions = 1 + float(op.get("EstimateRebinds", "0")) + float(op.get("EstimateRewinds", "0"))
            refs = [dict(item.attrib) for item in op.findall("*/s:Object", NS)]
            # The graphical plan's local-cost contribution can be derived from
            # reported subtree costs. Keep the raw CPU/IO estimates separately;
            # nested-loop per-execution costs cannot simply be ranked unscaled.
            difference=float(op.get('EstimatedTotalSubtreeCost','0'))-sum(float(child.get('EstimatedTotalSubtreeCost','0')) for child in direct_relops(op))
            operators.append({"node_id": int(op.get("NodeId", "-1")), "physical": op.get("PhysicalOp"),
                              "logical": op.get("LogicalOp"), "estimated_rows_per_execution": estimate,
                              "estimated_executions": executions, "estimated_total_rows": estimate * executions,
                              "actual_rows": sum(float(item.get("ActualRows", "0")) for item in counters) if counters else None,
                              "actual_rows_read": sum(float(item.get("ActualRowsRead", "0")) for item in counters) if any("ActualRowsRead" in item.attrib for item in counters) else None,
                              "actual_executions": sum(float(item.get("ActualExecutions", "0")) for item in counters) if counters else None,
                              "estimated_cpu_cost": float(op.get("EstimateCPU", "0")),
                              "estimated_io_cost": float(op.get("EstimateIO", "0")),
                              "estimated_operator_cost": float(op.get("EstimateCPU", "0")) + float(op.get("EstimateIO", "0")),
                              "estimated_local_cost_from_subtrees":max(0,difference),
                              "raw_subtree_cost_difference":difference,
                              "estimated_subtree_cost": float(op.get("EstimatedTotalSubtreeCost", "0")),
                              "actual_cpu_ms_sum_threads": sum(float(item.get("ActualCPUms", "0")) for item in counters) if any("ActualCPUms" in item.attrib for item in counters) else None,
                              "actual_elapsed_ms_max_thread": max(float(item.get("ActualElapsedms", "0")) for item in counters) if any("ActualElapsedms" in item.attrib for item in counters) else None,
                              "objects": refs, "thread_counters": [dict(item.attrib) for item in counters]})
        runtime = plan.find("s:QueryTimeStats", NS)
        statements.append({"statement": statement.get("StatementText"), "estimated_statement_rows": statement.get("StatementEstRows"),
                           "estimated_subtree_cost": statement.get("StatementSubTreeCost"),
                           "query_time_stats": dict(runtime.attrib) if runtime is not None else None,
                           "operators": operators,
                           "most_expensive_estimated_operators": sorted(operators, key=lambda op: op["estimated_local_cost_from_subtrees"], reverse=True)[:5],
                           "largest_observed_inclusive_cpu_operators": sorted(operators, key=lambda op: op["actual_cpu_ms_sum_threads"] if op["actual_cpu_ms_sum_threads"] is not None else -1, reverse=True)[:5],
                           "statistics_used": [dict(stat.attrib) for stat in plan.findall("s:OptimizerStatsUsage/s:StatisticsInfo", NS)],
                           "partitions_accessed": [{**dict(item.attrib),"ranges":[dict(child.attrib) for child in item]} for item in plan.findall(".//s:PartitionsAccessed", NS)],
                           "warnings": [ET.tostring(item, encoding="unicode") for item in plan.findall(".//s:Warnings", NS)]})
    if not any(op["thread_counters"] for statement in statements for op in statement["operators"]):
        raise ValueError("XML contains no actual execution counters; estimated-only plans are not accepted")
    return {"statements": statements,
            "interpretation": "Costs are optimizer estimates, not milliseconds. Estimated ranking uses subtree cost minus immediate child subtree costs (negative residuals clamped, raw residual preserved); reported CPU+IO costs are also retained. Runtime node CPU/elapsed can include descendants and are not additive across operators. Actual rows sum threads/all executions; compare estimated total rows as well as per-execution estimates. Null counters mean SQL Server did not instrument that metric/operator, not measured zero."}


def capture(connection, sql, *, plan_path: Path | None = None):
    messages = []
    connection._conn.set_msghandler(lambda *args: messages.append(args[-1].decode(errors="replace")))
    result_sets, plans = [], []
    xml_setting = "ON" if plan_path is not None else "OFF"
    batch = f"SET STATISTICS IO ON; SET STATISTICS TIME ON; SET STATISTICS XML {xml_setting};\n{sql}\n;SET STATISTICS XML OFF; SET STATISTICS IO OFF; SET STATISTICS TIME OFF;"
    began = time.perf_counter()
    try:
        with connection.cursor() as cursor:
            cursor.execute(batch)
            while True:
                if cursor.description:
                    columns = [column[0] for column in cursor.description]
                    fetched = cursor.fetchall()
                    if len(columns) == 1 and fetched and isinstance(fetched[0][0], str) and "<ShowPlanXML" in fetched[0][0]:
                        plans.extend(row[0] for row in fetched)
                    else:
                        result_sets.append({"columns": columns, "row_count": len(fetched), "sha256": fingerprint(fetched),
                                            "sample": [[canonical(value) for value in row] for row in fetched[:10]]})
                if not cursor.nextset():
                    break
    finally:
        wall_ms = (time.perf_counter() - began) * 1000
        connection._conn.set_msghandler(None)
        # Restore session instrumentation even if SQL execution failed.
        with connection.cursor() as cursor:
            cursor.execute("SET STATISTICS XML OFF; SET STATISTICS IO OFF; SET STATISTICS TIME OFF")
    result = {**parse_messages(messages), "client_wall_ms": wall_ms, "result_sets": result_sets}
    if plan_path is not None:
        if not plans:
            raise ValueError("No actual XML execution plan was returned")
        result["plans"] = []
        for index, xml in enumerate(plans):
            path = plan_path if len(plans) == 1 else plan_path.with_name(plan_path.stem + f"_{index}" + plan_path.suffix)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(xml, encoding="utf-8")
            result["plans"].append({"path": str(path), "analysis": parse_plan(xml)})
    return result


def equivalent(left, right):
    return [(item["row_count"], item["sha256"]) for item in left["result_sets"]] == [(item["row_count"], item["sha256"]) for item in right["result_sets"]]


def summarize(samples):
    return {"runs": len(samples), **{f"median_{field}": median(sample[field] for sample in samples)
            for field in ("client_wall_ms", "server_elapsed_ms", "cpu_ms", "logical_reads", "physical_reads")}}


def measure_pair(connection, variants, directory, *, repeats=7):
    """Warm each variant, capture a separate actual plan, then alternate timing order."""
    directory.mkdir(parents=True, exist_ok=True)
    result = {}
    for name, sql in variants.items():
        capture(connection, sql)  # Untimed warm-up is excluded from summaries.
        plan = capture(connection, sql, plan_path=directory / (name + ".sqlplan"))
        result[name] = {"plan_capture": plan, "samples": []}
    names = list(variants)
    for round_number in range(repeats):
        order = names if round_number % 2 == 0 else list(reversed(names))
        for name in order:
            sample = capture(connection, variants[name])
            sample["round"] = round_number
            if not equivalent(sample, result[name]["plan_capture"]):
                raise ValueError("Repeated execution changed query results")
            result[name]["samples"].append(sample)
    for item in result.values():
        item["summary"] = summarize(item["samples"])
    save_json(directory / "measurements.json", result)
    return result


def percentage_change(before, after):
    return None if before == 0 else 100 * (before - after) / before


def timestamp():
    return datetime.now(timezone.utc).isoformat()
