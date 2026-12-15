"""Observed B+ tree levels/page occupancy and separately labelled height estimates."""

import math

from query_optimization.indexes import DEFINITIONS


def describe_indexes(cursor, keys):
    result = {}
    for key in keys:
        item = DEFINITIONS[key]
        cursor.execute("SELECT object_id,index_id FROM sys.indexes WHERE object_id=OBJECT_ID(%s) AND name=%s",
                       ("dbo." + item["table"], item["name"]))
        object_id, index_id = cursor.fetchone()
        cursor.execute("""SELECT index_level,index_depth,page_count,record_count,avg_record_size_in_bytes,
            avg_page_space_used_in_percent FROM sys.dm_db_index_physical_stats(DB_ID(),%s,%s,NULL,'DETAILED')
            WHERE alloc_unit_type_desc='IN_ROW_DATA' ORDER BY index_level""", (object_id,index_id))
        names = [column[0] for column in cursor.description]
        levels = [dict(zip(names,row,strict=True)) for row in cursor.fetchall()]
        cursor.execute("""SELECT c.name,c.max_length,ic.key_ordinal,ic.is_included_column,ic.is_descending_key
            FROM sys.index_columns ic JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
            WHERE ic.object_id=%s AND ic.index_id=%s ORDER BY ic.key_ordinal,c.column_id""", (object_id,index_id))
        names = [column[0] for column in cursor.description]
        columns = [dict(zip(names,row,strict=True)) for row in cursor.fetchall()]
        leaf = next(level for level in levels if level["index_level"] == 0)
        # Rowstore nonclustered branches need the clustering locator when not
        # already in the declared key. All tested base tables have bigint PKs.
        declared = sum(col["max_length"] for col in columns if col["key_ordinal"]>0)
        clustering_key = "booking_id" if item["table"] == "Booking" else "payment_id"
        locator = 0 if any(col["name"] == clustering_key and col["key_ordinal"]>0 for col in columns) else 8
        assumed_overhead, child_pointer, slot = 9, 6, 2
        theoretical_fanout = max(2, math.floor((8192-96)/(declared+locator+assumed_overhead+child_pointer+slot)))
        leaf_capacity = max(1, math.floor((8192-96)/(leaf["avg_record_size_in_bytes"]+slot)))
        estimated_leaves = math.ceil(leaf["record_count"]/leaf_capacity)
        estimated_height = 1 if estimated_leaves<=1 else 1+math.ceil(math.log(estimated_leaves,theoretical_fanout))
        result[key] = {"table":item["table"],"index":item["name"],"observed_levels":levels,"columns":columns,
                       "observed_height":leaf["index_depth"],"observed_total_pages":sum(level["page_count"] for level in levels),
                       "observed_bytes":8192*sum(level["page_count"] for level in levels),
                       "theoretical_estimate":{"page_bytes":8192,"page_header_bytes":96,"slot_bytes":slot,
                           "declared_max_key_bytes":declared,"implicit_locator_bytes":locator,
                           "assumed_branch_record_overhead_bytes":assumed_overhead,"child_page_pointer_bytes":child_pointer,
                           "max_fanout":theoretical_fanout,"leaf_records_per_page":leaf_capacity,
                           "leaf_pages":estimated_leaves,"height":estimated_height},
                       "observed_average_nonleaf_records_per_page":[level["record_count"]/level["page_count"] for level in levels if level["index_level"]>0 and level["page_count"]],
                       "estimate_limits":"Max-key-width/overhead approximation; variable key lengths, fill, separators, null maps and page splits affect real fan-out. Actual depth is separately observed from the DMV."}
    return result
