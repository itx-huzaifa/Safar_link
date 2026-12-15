"""Isolated stale-statistics, B+ tree/hash-partition and index write-cost experiments."""

import argparse
import json
from pathlib import Path
from statistics import median

from backend.app.database import sqlserver_connection
from data_generation.common import save_json
from query_optimization import indexes
from query_optimization.lab import cleanup, execute_file, laboratory
from query_optimization.measure import capture, equivalent, measure_pair, summarize, timestamp
from scripts.infra_common import ROOT
from scripts.initialize_schema import application_database

SQL = ROOT / "query_optimization/sql"


def rowsets(cursor, sql, values=()):
    cursor.execute(sql, values)
    result = []
    while True:
        if cursor.description:
            columns = [column[0] for column in cursor.description]
            result.append([dict(zip(columns,row,strict=True)) for row in cursor.fetchall()])
        if not cursor.nextset():
            return result


def stats_metadata(cursor):
    metadata = rowsets(cursor,"""SELECT s.name,s.no_recompute,p.last_updated,p.rows,p.rows_sampled,p.steps,p.modification_counter
        FROM sys.stats s CROSS APPLY sys.dm_db_stats_properties(s.object_id,s.stats_id) p
        WHERE s.object_id=OBJECT_ID('qp6.StatisticsBooking') AND s.name='IX_P6_Lab_Passenger'""")[0]
    histogram = rowsets(cursor,"DBCC SHOW_STATISTICS ('qp6.StatisticsBooking','IX_P6_Lab_Passenger') WITH STAT_HEADER,HISTOGRAM")
    return {"metadata":metadata,"header":histogram[0],"histogram":histogram[1]}


def statistics_experiment(connection, output, repeats):
    cursor = connection.cursor()
    execute_file(cursor, SQL / "statistics_setup.sql")
    query = (SQL / "statistics_query.sql").read_text()
    result = {"captured_at":timestamp(),"method":"NORECOMPUTE only on one isolated index statistic; identical OPTION(RECOMPILE) in all stages; no global flags/cache changes"}
    result["fresh_before_shift"] = {"statistics":stats_metadata(cursor),
        "measurement":measure_pair(connection,{"query":query},output/"fresh_before_shift",repeats=repeats)["query"]}
    execute_file(cursor, SQL / "statistics_shift.sql")
    result["stale_after_shift"] = {"statistics":stats_metadata(cursor),
        "measurement":measure_pair(connection,{"query":query},output/"stale_after_shift",repeats=repeats)["query"]}
    execute_file(cursor, SQL / "statistics_refresh.sql")
    result["updated_after_shift"] = {"statistics":stats_metadata(cursor),
        "measurement":measure_pair(connection,{"query":query},output/"updated_after_shift",repeats=repeats)["query"]}
    same = equivalent(result["stale_after_shift"]["measurement"]["plan_capture"], result["updated_after_shift"]["measurement"]["plan_capture"])
    if not same:
        raise ValueError("Statistics refresh changed results")
    result["stale_updated_results_identical"] = same
    result["comparison_limit"] = "Before-shift has a different result size; improvement comparisons are only stale vs refreshed on the same post-shift data."
    save_json(output / "statistics.json",result)
    cursor.execute("DROP TABLE qp6.StatisticsBooking")
    print("Statistics experiment: stale/refreshed result fingerprints match",flush=True)
    return result


def hash_experiment(connection, output, repeats):
    cursor=connection.cursor()
    execute_file(cursor, SQL / "hash_setup.sql")
    columns="booking_id,passenger_id,trip_id,quoted_fare,booking_status,created_at"
    tree_full=capture(connection,f"SELECT {columns} FROM qp6.TreeBooking ORDER BY booking_id;")
    hash_full=capture(connection,f"SELECT {columns} FROM qp6.HashBooking ORDER BY booking_id;")
    if not equivalent(tree_full,hash_full):
        raise ValueError("Hash/tree source payloads differ")
    result={"captured_at":timestamp(),"payload_rows":tree_full["result_sets"][0]["row_count"],"payload_fingerprints_identical":True,
            "mechanism":"Hash bucket = booking_id modulo 64; partitioned heap with 64 PRIMARY partitions; no hash index is claimed",
            "memory_optimized_decision":"Developer 2022 supports XTP but this DB has no MEMORY_OPTIMIZED_DATA filegroup. Avoid an irreversible last-container/filegroup addition; use genuine hash partitioning in this existing database."}
    result["single_equality_plans"]={}
    for name,table,predicate in (("btree","TreeBooking","booking_id=71"),("hash_partition","HashBooking","booking_id=71 AND hash_bucket=7")):
        result["single_equality_plans"][name]=capture(connection,f"SELECT {columns} FROM qp6.{table} WHERE {predicate};",plan_path=output/(name+".sqlplan"))
    if not equivalent(*result["single_equality_plans"].values()):
        raise ValueError("Equality lookup results differ")
    loops={}
    for name,table,extra in (("btree","TreeBooking",""),("hash_partition","HashBooking"," AND hash_bucket=CONVERT(int,@key % 64)")):
        loops[name]=f"""SET NOCOUNT ON;
DECLARE @i int=0,@key bigint,@checksum bigint=0;
WHILE @i<256 BEGIN
 SET @key=CONVERT(bigint,(@i*7919)%120000)+1;
 SELECT @checksum=@checksum+booking_id FROM qp6.{table} WHERE booking_id=@key{extra};
 SET @i=@i+1;
END;
SELECT @i probes,@checksum checksum_sum;"""
        (output/(name+"_equality_batch.sql")).parent.mkdir(parents=True,exist_ok=True)
        (output/(name+"_equality_batch.sql")).write_text(loops[name]+"\n")
    # Only single-probe plans are captured: XML instrumentation for 256 loop
    # statements would substantially distort the equality timing experiment.
    samples={name:[] for name in loops}
    for sql in loops.values(): capture(connection,sql)
    for repetition in range(repeats):
        for name in (list(loops) if repetition%2==0 else list(reversed(loops))):
            samples[name].append(capture(connection,loops[name]))
    for name in loops:
        if not all(equivalent(sample,samples['btree'][0]) for sample in samples[name]):
            raise ValueError("Equality batch checksum changed")
    result["batch_equality"]={name:{"samples":values,"summary":summarize(values),
        "median_amortized_wall_ms_per_probe":median(value["client_wall_ms"] for value in values)/256,
        "median_reads_per_probe":median(value["logical_reads"] for value in values)/256} for name,values in samples.items()}
    result["batch_timing_scope"]="256 deterministic probes/batch. Median amortized wall per probe includes T-SQL loop and instrumentation overhead. Per-statement TIME counters are retained but are not asserted to be exclusive batch CPU. No forced join/index/access path."
    result["partition_rows"]=rowsets(cursor,"""SELECT partition_number,rows FROM sys.partitions
        WHERE object_id=OBJECT_ID('qp6.HashBooking') AND index_id=0 ORDER BY partition_number""")[0]
    result["storage"]=rowsets(cursor,"""SELECT OBJECT_NAME(object_id) table_name,index_id,
        SUM(reserved_page_count)*8192 reserved_bytes,SUM(used_page_count)*8192 used_bytes
        FROM sys.dm_db_partition_stats WHERE object_id IN (OBJECT_ID('qp6.TreeBooking'),OBJECT_ID('qp6.HashBooking'))
        GROUP BY object_id,index_id ORDER BY table_name,index_id""")[0]
    result["tree_observed_levels"]=rowsets(cursor,"""SELECT index_level,index_depth,page_count,record_count,avg_record_size_in_bytes
        FROM sys.dm_db_index_physical_stats(DB_ID(),OBJECT_ID('qp6.TreeBooking'),NULL,NULL,'DETAILED')
        WHERE index_id>0 AND alloc_unit_type_desc='IN_ROW_DATA' ORDER BY index_level""")[0]
    save_json(output/"hash_comparison.json",result)
    cursor.execute("DROP TABLE qp6.TreeBooking; DROP TABLE qp6.HashBooking; DROP PARTITION SCHEME PS_P6_HashBucket; DROP PARTITION FUNCTION PF_P6_HashBucket")
    print("Hash experiment: equal 120,000-row payloads and matching equality checksums",flush=True)
    return result


def write_experiment(connection, output, repeats):
    cursor=connection.cursor()
    execute_file(cursor,SQL/"write_setup.sql")
    read_sql=(SQL/"q4_rewrite.sql").read_text().replace("dbo.Booking","qp6.WriteBooking")
    update_sql=(SQL/"write_update.sql").read_text()
    output.mkdir(parents=True,exist_ok=True)
    result={"captured_at":timestamp(),"cohort_rows":20000,"read":"latest twenty detailed bookings for passenger 71",
            "write":"committed HELD-to-CONFIRMED status/timestamp update on 20,000 cloned rows; reset outside timing",
            "scope":"Physical index-maintenance experiment only: cloned rows have no business triggers/FKs. Not end-to-end booking API throughput.",
            "rounds":[]}
    for round_number in range(repeats):
        for indexed in ((False,True) if round_number%2==0 else (True,False)):
            cursor.execute("IF EXISTS(SELECT 1 FROM sys.indexes WHERE object_id=OBJECT_ID('qp6.WriteBooking') AND name='IX_P6_Booking_PassengerRecent') DROP INDEX IX_P6_Booking_PassengerRecent ON qp6.WriteBooking")
            execute_file(cursor,SQL/"write_reset.sql")
            if indexed: cursor.execute(indexes.create_sql("passenger_recent",schema="qp6",table="WriteBooking"))
            # Warm the same physical transition, then restore the cohort. This
            # avoids silently comparing first split/allocation cost with warm updates.
            capture(connection,update_sql); execute_file(cursor,SQL/"write_reset.sql")
            capture(connection,read_sql)
            read_sample=capture(connection,read_sql,plan_path=output/("read_indexed.sqlplan" if indexed else "read_unindexed.sqlplan")) if round_number==0 else capture(connection,read_sql)
            # Plan serialization is excluded from the read timing sample.
            if round_number==0:
                read_plan=read_sample
                read_sample=capture(connection,read_sql)
            else: read_plan=None
            write_sample=capture(connection,update_sql)
            if write_sample['result_sets'][0]['sample'][0][0]!=20000:
                raise ValueError("Write experiment did not modify its exact cohort")
            storage=rowsets(cursor,"""SELECT SUM(reserved_page_count)*8192 index_reserved_bytes
                FROM sys.dm_db_partition_stats WHERE object_id=OBJECT_ID('qp6.WriteBooking')
                AND index_id=COALESCE((SELECT index_id FROM sys.indexes WHERE object_id=OBJECT_ID('qp6.WriteBooking') AND name='IX_P6_Booking_PassengerRecent'),-1)""")[0][0]
            result["rounds"].append({"round":round_number,"indexed":indexed,"read":read_sample,"read_plan":read_plan,
                                      "write":write_sample,"index_storage":storage})
    result["summary"]={}
    if not all(equivalent(row['read'],result['rounds'][0]['read']) for row in result['rounds']):
        raise ValueError("Covering-index trade-off changed the returned history")
    result['read_results_identical']=True
    for indexed in (False,True):
        runs=[row for row in result['rounds'] if row['indexed']==indexed]
        read=summarize([row['read'] for row in runs]); write=summarize([row['write'] for row in runs])
        result['summary']['indexed' if indexed else 'unindexed']={'read':read,'write':write,
            'median_updated_rows_per_second':20000/(write['median_client_wall_ms']/1000),
            'median_index_reserved_bytes':median((row['index_storage']['index_reserved_bytes'] or 0) for row in runs)}
    a,b=result['summary']['unindexed'],result['summary']['indexed']
    read_gain=a['read']['median_client_wall_ms']-b['read']['median_client_wall_ms']
    extra_write_per_row=(b['write']['median_client_wall_ms']-a['write']['median_client_wall_ms'])/20000
    result['cost_model']={'read_request_unit':'one latest-20 history request','write_unit':'one status/timestamp row update, amortized from the 20,000-row batch',
                          'read_saving_ms':read_gain,'extra_write_ms_per_row':extra_write_per_row,
                          'break_even_reads_per_write':max(0,extra_write_per_row)/read_gain if read_gain>0 else None,
                          'ratio_source':'Awaiting the actual documented case-study ratio; no ratio is invented.',
                          'limitations':'Batch-amortized write cost is not a single-row transactional latency; cache contention and trigger overhead differ in the real workload.'}
    save_json(output/"write_tradeoff.json",result)
    cursor.execute("DROP TABLE qp6.WriteBooking")
    print("Write trade-off experiment: committed updates measured on isolated copy",flush=True)
    return result


def write_plan_capture(connection,output):
    """Additional real write plans, separate from all timing samples."""
    cursor=connection.cursor(); execute_file(cursor,SQL/'write_setup.sql')
    result={'captured_at':timestamp(),'timing_scope':'Representative actual UPDATE plans only; excluded from seven-run write medians','plans':{}}
    for indexed in (False,True):
        execute_file(cursor,SQL/'write_reset.sql')
        if indexed: cursor.execute(indexes.create_sql('passenger_recent',schema='qp6',table='WriteBooking'))
        name='indexed' if indexed else 'unindexed'
        result['plans'][name]=capture(connection,(SQL/'write_update.sql').read_text(),plan_path=output/(f'update_{name}.sqlplan'))
        if result['plans'][name]['result_sets'][0]['sample'][0][0]!=20000:
            raise ValueError('Write-plan capture modified an unexpected cohort')
    save_json(output/'write_plans.json',result)
    cursor.execute('DROP TABLE qp6.WriteBooking')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=ROOT/"evidence/phase6_experiments")
    parser.add_argument("--repeats",type=int,default=7)
    parser.add_argument("--cleanup",action="store_true",help="Explicitly clean only the ownership-marked Phase 6 laboratory")
    parser.add_argument("--write-plans-only",action="store_true",help="Capture representative UPDATE plans without repeating the measured experiments")
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with sqlserver_connection(database=application_database(),autocommit=True,timeout=180) as connection:
        cursor=connection.cursor(); cursor.execute(indexes.SETTINGS)
        if args.cleanup:
            cleanup(cursor); print("Owned laboratory cleanup completed"); return
        try:
            with laboratory(cursor):
                if args.write_plans_only:
                    write_plan_capture(connection,args.output/'write_tradeoff')
                else:
                    statistics_experiment(connection,args.output/"statistics",args.repeats)
                    hash_experiment(connection,args.output/"hash",args.repeats)
                    write_experiment(connection,args.output/"write_tradeoff",args.repeats)
        except Exception as error:
            save_json(args.output/"failure.json",{'status':'failed','error_type':type(error).__name__})
            raise SystemExit(1) from None
    save_json(args.output/"completion.json",{'status':'passed','captured_at':timestamp(),'laboratory_removed':True})


if __name__=="__main__":
    main()
