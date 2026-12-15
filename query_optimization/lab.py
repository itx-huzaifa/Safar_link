"""Ownership-checked experimental schema. No unrelated object is dropped."""

from contextlib import contextmanager
import re

LAB_OWNER = "SafarLink Phase 6 group 3 isolated experiments"
TABLES = ("StatisticsBooking", "HashBooking", "TreeBooking", "WriteBooking")


def execute_file(cursor, path):
    for batch in re.split(r"(?im)^\s*GO\s*$", path.read_text()):
        if batch.strip():
            cursor.execute(batch)


def cleanup(cursor):
    cursor.execute("SELECT CAST(value AS nvarchar(200)) FROM sys.extended_properties WHERE class=3 AND major_id=SCHEMA_ID('qp6') AND name='SafarLinkOwner'")
    marker = cursor.fetchone()
    if marker is None:
        cursor.execute("SELECT SCHEMA_ID('qp6')")
        if cursor.fetchone()[0] is not None:
            raise ValueError("Refusing to clean an unowned qp6 schema")
        return
    if marker[0] != LAB_OWNER:
        raise ValueError("Experimental schema owner marker does not match")
    cursor.execute("SELECT name FROM sys.objects WHERE schema_id=SCHEMA_ID('qp6') AND type='U'")
    if any(row[0] not in TABLES for row in cursor.fetchall()):
        raise ValueError("Unexpected experimental table; preserve it for manual review")
    for table in TABLES:
        cursor.execute(f"IF OBJECT_ID('qp6.{table}','U') IS NOT NULL DROP TABLE qp6.[{table}]")
    # Partition schema/function names are reserved only after the ownership marker.
    cursor.execute("IF EXISTS(SELECT 1 FROM sys.partition_schemes WHERE name='PS_P6_HashBucket') DROP PARTITION SCHEME PS_P6_HashBucket")
    cursor.execute("IF EXISTS(SELECT 1 FROM sys.partition_functions WHERE name='PF_P6_HashBucket') DROP PARTITION FUNCTION PF_P6_HashBucket")
    cursor.execute("DROP SCHEMA qp6")


@contextmanager
def laboratory(cursor):
    cursor.execute("SELECT SCHEMA_ID('qp6')")
    if cursor.fetchone()[0] is not None:
        raise ValueError("qp6 already exists; review ownership and use the explicit --cleanup command")
    cursor.execute("SELECT name FROM sys.partition_functions WHERE name='PF_P6_HashBucket' UNION ALL SELECT name FROM sys.partition_schemes WHERE name='PS_P6_HashBucket'")
    if cursor.fetchall():
        raise ValueError("Reserved partition name already exists; no object was changed")
    cursor.execute("CREATE SCHEMA qp6")
    cursor.execute("EXEC sys.sp_addextendedproperty @name='SafarLinkOwner',@value=%s,@level0type='SCHEMA',@level0name='qp6'", (LAB_OWNER,))
    try:
        yield
    finally:
        cleanup(cursor)
