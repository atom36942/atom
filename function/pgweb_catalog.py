# import
import asyncpg
from .monitor import func_monitor_database_upgrade
from .monitor import func_monitor_wal_read
from .pgweb_common import func_pgweb_jsonable
from .pgweb_common import func_pgweb_latest_first
from .pgweb_common import func_pgweb_regclass

# function
async def func_pgweb_schema(*, pool: asyncpg.Pool, cache_table: dict = None, timeout_sec: int = 30) -> dict:
    """Database name, server version and the public tree (non-extension tables, views, materialized views) in one query; each table's single-column primary key goes into cache_table, so opening it reads its rows and columns at the same time."""
    records = await pool.fetch("""
        SELECT current_database() AS database, version() AS version, t.*
        FROM (SELECT 1) one LEFT JOIN (
          SELECT n.nspname AS schema_name, c.relname AS name,
                 CASE
                   WHEN c.relkind IN ('r','p') THEN 'table'
                   WHEN c.relkind = 'v' THEN 'view'
                   WHEN c.relkind = 'm' THEN 'materialized_view'
                 END AS kind,
                 k.attname AS pk, format_type(k.atttypid, k.atttypmod) AS pk_type
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          LEFT JOIN LATERAL (SELECT a.attname, a.atttypid, a.atttypmod FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
                             WHERE i.indrelid = c.oid AND i.indisprimary AND i.indnkeyatts = 1) k ON true
          WHERE c.relkind IN ('r','p','v','m') AND n.nspname = 'public' AND NOT c.relispartition
            AND (c.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype = 'e')
        ) t ON true
        ORDER BY t.schema_name, t.name""", timeout=timeout_sec)
    tree, keys = {}, {}
    for row in records:
        if row["name"] is None: continue    # no tables: the one row only carries the database name
        tree.setdefault(row["schema_name"], {}).setdefault(row["kind"], []).append({"name": row["name"]})
        keys[row["name"]] = {"pk": row["pk"], "latest_first": func_pgweb_latest_first(pk=row["pk"], pk_type=row["pk_type"])}
    if cache_table is not None:
        cache_table.clear()
        cache_table.update(keys)
    return {"tree": tree, "database": records[0]["database"], "version": records[0]["version"].split(" on ")[0]}

async def func_pgweb_info(*, pool: asyncpg.Pool, connection_url: str, timeout_sec: int = 30) -> dict:
    """Return database properties plus user-owned and extension-owned public object counts and sizes, in one round trip."""
    row = await pool.fetchrow("""
        WITH ext AS (SELECT classid, objid FROM pg_depend WHERE deptype = 'e'),
        rel AS (SELECT c.oid, c.relkind, c.relispartition, (c.oid, 'pg_class'::regclass) IN (SELECT objid, classid FROM ext) AS is_ext
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'),
        routine AS (SELECT p.prokind, (p.oid, 'pg_proc'::regclass) IN (SELECT objid, classid FROM ext) AS is_ext
                    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public'),
        user_table AS (SELECT oid FROM rel WHERE relkind IN ('r','p') AND NOT relispartition AND NOT is_ext)
        SELECT current_database() AS database, current_user AS user_name, current_setting('server_version') AS version,
               pg_database_size(current_database()) AS database_size_bytes,
               pg_encoding_to_char(d.encoding) AS encoding, d.datcollate AS collation, current_setting('TimeZone') AS time_zone,
               (SELECT count(*) FROM user_table) AS tables,
               (SELECT count(*) FROM rel WHERE relkind = 'v' AND NOT is_ext) AS views,
               (SELECT count(*) FROM rel WHERE relkind = 'm' AND NOT is_ext) AS materialized_views,
               (SELECT count(*) FROM rel WHERE relkind IN ('i','I') AND NOT is_ext) AS indexes,
               (SELECT coalesce(sum(pg_table_size(oid)), 0) FROM user_table) AS tables_size_bytes,
               (SELECT coalesce(sum(pg_table_size(oid)), 0) FROM rel WHERE relkind = 'm' AND NOT is_ext) AS materialized_views_size_bytes,
               (SELECT coalesce(sum(pg_relation_size(oid)), 0) FROM rel WHERE relkind = 'i' AND NOT is_ext) AS indexes_size_bytes,
               (SELECT coalesce(sum(pg_relation_size(oid)), 0) FROM rel WHERE relkind = 'S' AND NOT is_ext) AS sequences_size_bytes,
               (SELECT count(*) FROM rel WHERE relkind = 'S' AND NOT is_ext) AS sequences,
               (SELECT count(*) FROM routine WHERE prokind IN ('f','w') AND NOT is_ext) AS functions,
               (SELECT count(*) FROM routine WHERE prokind = 'p' AND NOT is_ext) AS procedures,
               (SELECT count(*) FROM pg_attribute a JOIN user_table t ON t.oid = a.attrelid WHERE a.attnum > 0 AND NOT a.attisdropped) AS columns,
               (SELECT count(*) FROM pg_constraint c JOIN user_table t ON t.oid = c.conrelid) AS constraints,
               (SELECT count(*) FROM pg_constraint c JOIN user_table t ON t.oid = c.conrelid WHERE c.contype = 'p') AS primary_keys,
               (SELECT count(*) FROM pg_constraint c JOIN user_table t ON t.oid = c.conrelid WHERE c.contype = 'f') AS foreign_keys,
               (SELECT count(*) FROM pg_constraint c JOIN user_table t ON t.oid = c.conrelid WHERE c.contype = 'u') AS unique_constraints,
               (SELECT count(*) FROM pg_policy p JOIN user_table t ON t.oid = p.polrelid) AS policies,
               (SELECT count(*) FROM pg_trigger t JOIN rel r ON r.oid = t.tgrelid
                WHERE NOT t.tgisinternal AND NOT r.is_ext AND (t.oid, 'pg_trigger'::regclass) NOT IN (SELECT objid, classid FROM ext)) AS triggers,
               (SELECT count(*) FROM pg_trigger t JOIN rel r ON r.oid = t.tgrelid WHERE t.tgisinternal) AS internal_triggers,
               (SELECT count(*) FROM pg_extension) AS extension_count,
               (SELECT count(*) FROM rel WHERE is_ext) AS extension_relations,
               (SELECT count(*) FROM routine WHERE is_ext) AS extension_routines
        FROM pg_database d WHERE d.datname = current_database()""", timeout=timeout_sec)
    return {**{key: func_pgweb_jsonable(value=value) for key, value in row.items()}, "connection_url": connection_url, "schema_scope": "public"}

def func_pgweb_size_sql(*, expr: str) -> str:
    """SQL showing a size in bytes (expr) as megabytes, two decimals under 10 MB: "12.34 MB"."""
    return f"to_char(({expr})/1048576.0, CASE WHEN ({expr}) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB'"

def func_pgweb_relation_sql(*, relkinds: str, counts: str = "") -> str:
    """The catalog query of one relation kind (tables, views, materialized views): each user-owned one in public with its size and estimated rows; counts adds per-table column, index, constraint, trigger and policy counts."""
    return f"""
            SELECT n.nspname AS schema, c.relname AS name, $1::text AS type, pg_get_userbyid(c.relowner) AS owner, {counts}
                   CASE WHEN c.relkind IN ('r','p','m') THEN {func_pgweb_size_sql(expr="pg_total_relation_size(c.oid)")} ELSE '—' END AS size,
                   c.reltuples::bigint AS estimated_rows
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind IN ({relkinds}) AND NOT c.relispartition
              AND (c.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY c.relname"""  # noqa: S608 - fixed relkind values and column list only

PGWEB_TABLE_COUNTS_SQL = """(SELECT count(*) FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped) AS columns,
                   (SELECT count(*) FROM pg_index i WHERE i.indrelid=c.oid) AS indexes,
                   (SELECT count(*) FROM pg_constraint con WHERE con.conrelid=c.oid) AS constraints,
                   (SELECT count(*) FROM pg_trigger t WHERE t.tgrelid=c.oid AND NOT t.tgisinternal) AS triggers,
                   (SELECT count(*) FROM pg_policy p WHERE p.polrelid=c.oid) AS policies,"""
PGWEB_CONSTRAINT_SQL = """
            SELECT n.nspname AS schema, c.relname AS table_name, con.conname AS name,
                   CASE con.contype WHEN 'p' THEN 'Primary key' WHEN 'f' THEN 'Foreign key'
                     WHEN 'u' THEN 'Unique' WHEN 'c' THEN 'Check' WHEN 'x' THEN 'Exclusion'
                     ELSE con.contype::text END AS type,
                   COALESCE((SELECT string_agg(a.attname, ', ' ORDER BY k.ord)
                     FROM unnest(con.conkey) WITH ORDINALITY k(attnum,ord)
                     JOIN pg_attribute a ON a.attrelid=con.conrelid AND a.attnum=k.attnum),'') AS columns,
                   CASE WHEN con.confrelid<>0 THEN con.confrelid::regclass::text END AS "references",
                   con.convalidated AS validated, pg_get_constraintdef(con.oid,true) AS definition
            FROM pg_constraint con JOIN pg_class c ON c.oid=con.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND ($1::text IS NULL OR con.contype::text=$1)
              AND (c.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY c.relname,con.conname"""
PGWEB_ROUTINE_SQL = """
            SELECT n.nspname AS schema, p.proname AS name, pg_get_userbyid(p.proowner) AS owner,
                   CASE p.prokind WHEN 'p' THEN 'Procedure' WHEN 'w' THEN 'Window function' ELSE 'Function' END AS type,
                   pg_get_function_identity_arguments(p.oid) AS arguments,
                   pg_get_function_result(p.oid) AS result, l.lanname AS language,
                   pg_get_functiondef(p.oid) AS definition
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_language l ON l.oid=p.prolang
            WHERE n.nspname='public' AND p.prokind::text = ANY($1::text[])
              AND (p.oid, 'pg_proc'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY p.proname, pg_get_function_identity_arguments(p.oid)"""
PGWEB_TRIGGER_SQL = """
            SELECT n.nspname AS schema, c.relname AS table_name, t.tgname AS name,
                   CASE t.tgenabled WHEN 'D' THEN 'Disabled' WHEN 'R' THEN 'Replica' WHEN 'A' THEN 'Always' ELSE 'Enabled' END AS enabled,
                   p.proname AS function, pg_get_triggerdef(t.oid) AS definition
            FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_proc p ON p.oid=t.tgfoid WHERE n.nspname='public' AND t.tgisinternal=$1
              AND ($1 OR (t.oid, 'pg_trigger'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e'))
            ORDER BY c.relname,t.tgname"""
PGWEB_CATALOG_SQL = {
    "tables": (func_pgweb_relation_sql(relkinds="'r','p'", counts=PGWEB_TABLE_COUNTS_SQL), ("Table",)),
    "views": (func_pgweb_relation_sql(relkinds="'v'"), ("View",)),
    "materialized_views": (func_pgweb_relation_sql(relkinds="'m'"), ("Materialized view",)),
    "columns": ("""
            SELECT n.nspname AS schema, c.relname AS table_name, a.attnum AS position, a.attname AS name,
                   format_type(a.atttypid,a.atttypmod) AS type, NOT a.attnotnull AS nullable,
                   pg_get_expr(ad.adbin,ad.adrelid) AS default_value,
                   CASE a.attidentity WHEN 'a' THEN 'Identity always' WHEN 'd' THEN 'Identity by default'
                     ELSE CASE WHEN a.attgenerated<>'' THEN pg_get_expr(ad.adbin,ad.adrelid) END END AS generated
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            LEFT JOIN pg_attrdef ad ON ad.adrelid=a.attrelid AND ad.adnum=a.attnum
            WHERE n.nspname='public' AND c.relkind IN ('r','p') AND NOT c.relispartition
              AND a.attnum>0 AND NOT a.attisdropped
              AND (c.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY c.relname,a.attnum""", ()),
    "indexes": (f"""
            SELECT n.nspname AS schema, i.relname AS name, t.relname AS table_name,
                   am.amname AS method, x.indisunique AS unique, x.indisprimary AS primary,
                   {func_pgweb_size_sql(expr="pg_relation_size(i.oid)")} AS size, pg_get_indexdef(i.oid) AS definition
            FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid JOIN pg_class t ON t.oid=x.indrelid
            JOIN pg_namespace n ON n.oid=i.relnamespace JOIN pg_am am ON am.oid=i.relam
            WHERE n.nspname='public' AND (i.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e') ORDER BY i.relname""", ()),    # noqa: S608 - constant SQL, sizes from func_pgweb_size_sql
    "constraints": (PGWEB_CONSTRAINT_SQL, (None,)), "primary_keys": (PGWEB_CONSTRAINT_SQL, ("p",)), "foreign_keys": (PGWEB_CONSTRAINT_SQL, ("f",)), "unique_constraints": (PGWEB_CONSTRAINT_SQL, ("u",)),
    "policies": ("""
            SELECT schemaname AS schema, tablename AS table_name, policyname AS name,
                   CASE WHEN permissive='PERMISSIVE' THEN 'Permissive' ELSE 'Restrictive' END AS mode,
                   cmd AS command, COALESCE(array_to_string(roles,', '),'') AS roles,
                   qual AS using_expression, with_check AS check_expression
            FROM pg_policies p WHERE p.schemaname='public'
              AND (format('%I.%I',p.schemaname,p.tablename)::regclass::oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY tablename,policyname""", ()),
    "sequences": ("""
            SELECT schemaname AS schema, sequencename AS name, sequenceowner AS owner, data_type,
                   start_value, min_value, max_value, increment_by, cycle
            FROM pg_sequences WHERE schemaname='public' ORDER BY sequencename""", ()),
    "functions": (PGWEB_ROUTINE_SQL, (["f", "w"],)), "procedures": (PGWEB_ROUTINE_SQL, (["p"],)),
    "triggers": (PGWEB_TRIGGER_SQL, (False,)), "internal_triggers": (PGWEB_TRIGGER_SQL, (True,)),
    "extensions": ("""
            SELECT e.extname AS name, e.extversion AS version, n.nspname AS schema,
                   pg_get_userbyid(e.extowner) AS owner, obj_description(e.oid,'pg_extension') AS description
            FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace ORDER BY e.extname""", ()),
    "extension_relations": ("""
            SELECT e.extname AS extension, n.nspname AS schema, c.relname AS name,
                   CASE c.relkind WHEN 'r' THEN 'Table' WHEN 'p' THEN 'Partitioned table' WHEN 'v' THEN 'View'
                     WHEN 'm' THEN 'Materialized view' WHEN 'i' THEN 'Index' WHEN 'S' THEN 'Sequence' ELSE c.relkind::text END AS type
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_depend d ON d.objid=c.oid AND d.classid='pg_class'::regclass AND d.deptype='e'
            JOIN pg_extension e ON e.oid=d.refobjid WHERE n.nspname='public' ORDER BY e.extname,c.relname""", ()),
    "extension_routines": ("""
            SELECT e.extname AS extension, n.nspname AS schema, p.proname AS name,
                   CASE p.prokind WHEN 'p' THEN 'Procedure' WHEN 'w' THEN 'Window function' ELSE 'Function' END AS type,
                   pg_get_function_identity_arguments(p.oid) AS arguments, l.lanname AS language
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_language l ON l.oid=p.prolang
            JOIN pg_depend d ON d.objid=p.oid AND d.classid='pg_proc'::regclass AND d.deptype='e'
            JOIN pg_extension e ON e.oid=d.refobjid WHERE n.nspname='public' ORDER BY e.extname,p.proname""", ()),
}    # catalog kind -> (query, its arguments): each lazily requested public-schema list of the page's database view

async def func_pgweb_catalog(*, pool: asyncpg.Pool, kind: str, timeout_sec: int = 30) -> dict:
    """One lazily requested public-schema catalog (PGWEB_CATALOG_SQL); its columns come from the query itself."""
    if kind not in PGWEB_CATALOG_SQL: raise Exception(f"invalid catalog: {kind}")
    query, args = PGWEB_CATALOG_SQL[kind]
    async with pool.acquire() as conn:
        statement = await conn.prepare(query, timeout=timeout_sec)
        columns, records = [attribute.name for attribute in statement.get_attributes()], await statement.fetch(*args, timeout=timeout_sec)
    return {"columns": columns, "rows": [{key: func_pgweb_jsonable(value=value) for key, value in record.items()} for record in records]}

PGWEB_DETAIL_SQL = {
    "overview": (f"""
        SELECT n.nspname AS schema, pg_get_userbyid(c.relowner) AS owner,
               CASE c.relkind WHEN 'r' THEN 'Table' WHEN 'p' THEN 'Partitioned table'
                 WHEN 'v' THEN 'View' WHEN 'm' THEN 'Materialized view' WHEN 'f' THEN 'Foreign table'
                 ELSE c.relkind::text END AS kind,
               c.reltuples::bigint AS estimated_rows,
               {func_pgweb_size_sql(expr="pg_table_size(c.oid)")} AS table_size,
               {func_pgweb_size_sql(expr="pg_indexes_size(c.oid)")} AS index_size,
               {func_pgweb_size_sql(expr="pg_total_relation_size(c.oid)")} AS total_size,
               COALESCE(ts.spcname, 'pg_default') AS tablespace,
               CASE c.relpersistence WHEN 'p' THEN 'Permanent' WHEN 'u' THEN 'Unlogged' WHEN 't' THEN 'Temporary' END AS persistence,
               CASE WHEN c.relrowsecurity THEN CASE WHEN c.relforcerowsecurity THEN 'Forced' ELSE 'Enabled' END ELSE 'Disabled' END AS rls,
               obj_description(c.oid, 'pg_class') AS comment
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_tablespace ts ON ts.oid = c.reltablespace
        WHERE c.oid = $1::regclass""", False),    # noqa: S608 - constant SQL, sizes from func_pgweb_size_sql
    "indexes": (f"""
        SELECT idx.relname AS name, am.amname AS method,
               (SELECT string_agg(pg_get_indexdef(i.indexrelid, n, true), ', ' ORDER BY n)
                FROM generate_series(1, i.indnkeyatts) n) AS columns,
               i.indisunique AS is_unique, i.indisprimary AS is_primary,
               {func_pgweb_size_sql(expr="pg_relation_size(idx.oid)")} AS size,
               pg_get_expr(i.indpred, i.indrelid) AS predicate,
               pg_get_indexdef(i.indexrelid, 0, true) AS def
        FROM pg_index i JOIN pg_class idx ON idx.oid = i.indexrelid
        JOIN pg_am am ON am.oid = idx.relam
        WHERE i.indrelid = $1::regclass ORDER BY idx.relname""", False),    # noqa: S608 - constant SQL, sizes from func_pgweb_size_sql
    "constraints": ("""
        SELECT con.conname AS name,
               CASE con.contype WHEN 'p' THEN 'Primary key' WHEN 'f' THEN 'Foreign key' WHEN 'u' THEN 'Unique'
                 WHEN 'c' THEN 'Check' WHEN 'x' THEN 'Exclude' ELSE con.contype::text END AS kind,
               (SELECT string_agg(a.attname, ', ' ORDER BY keys.ord)
                FROM unnest(con.conkey) WITH ORDINALITY keys(attnum, ord)
                JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = keys.attnum) AS columns,
               CASE WHEN con.contype = 'f' THEN con.confrelid::regclass::text || ' (' ||
                 (SELECT string_agg(a.attname, ', ' ORDER BY keys.ord)
                  FROM unnest(con.confkey) WITH ORDINALITY keys(attnum, ord)
                  JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = keys.attnum) || ')' END AS reference,
               con.condeferrable AS deferrable, con.convalidated AS validated,
               pg_get_constraintdef(con.oid) AS def
        FROM pg_constraint con WHERE con.conrelid = $1::regclass AND con.contype <> 'n'
        ORDER BY con.contype, con.conname""", False),
    "statistics": ("""
        SELECT COALESCE(s.seq_scan, 0) AS seq_scan, COALESCE(s.idx_scan, 0) AS idx_scan,
               COALESCE(s.n_live_tup, 0) AS live_rows, COALESCE(s.n_dead_tup, 0) AS dead_rows,
               COALESCE(s.n_tup_ins, 0) AS inserts, COALESCE(s.n_tup_upd, 0) AS updates,
               COALESCE(s.n_tup_del, 0) AS deletes, COALESCE(s.n_tup_hot_upd, 0) AS hot_updates,
               s.last_vacuum::text, s.last_autovacuum::text, s.last_analyze::text, s.last_autoanalyze::text,
               COALESCE(io.heap_blks_hit, 0) AS heap_hits, COALESCE(io.heap_blks_read, 0) AS heap_reads,
               COALESCE(io.idx_blks_hit, 0) AS index_hits, COALESCE(io.idx_blks_read, 0) AS index_reads
        FROM pg_stat_user_tables s
        LEFT JOIN pg_statio_user_tables io ON io.relid = s.relid
        WHERE s.relid = $1::regclass""", False),
    "ddl": ("""
        WITH relation AS (
          SELECT c.oid, c.relkind, n.nspname AS schema_name, c.relname
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = $1::regclass
        ), column_lines AS (
          SELECT string_agg(format('%I %s%s%s', a.attname, format_type(a.atttypid, a.atttypmod),
                   CASE WHEN a.attidentity = 'a' THEN ' GENERATED ALWAYS AS IDENTITY'
                        WHEN a.attidentity = 'd' THEN ' GENERATED BY DEFAULT AS IDENTITY'
                        WHEN a.attgenerated = 's' THEN format(' GENERATED ALWAYS AS (%s) STORED', pg_get_expr(ad.adbin, ad.adrelid))
                        WHEN ad.adbin IS NOT NULL THEN ' DEFAULT ' || pg_get_expr(ad.adbin, ad.adrelid) ELSE '' END,
                   CASE WHEN a.attnotnull THEN ' NOT NULL' ELSE '' END), E',\n  ' ORDER BY a.attnum) AS lines
          FROM relation r JOIN pg_attribute a ON a.attrelid = r.oid
          LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
          WHERE a.attnum > 0 AND NOT a.attisdropped
        ), constraint_lines AS (
          SELECT string_agg(format('CONSTRAINT %I %s', con.conname, pg_get_constraintdef(con.oid, true)), E',\n  ' ORDER BY con.conname) AS lines
          FROM relation r JOIN pg_constraint con ON con.conrelid = r.oid WHERE con.contype <> 'n'
        ), statements AS (
          SELECT 1 AS ord, 'Relation'::text AS kind, r.relname AS name,
                 CASE WHEN r.relkind = 'v' THEN format('CREATE VIEW %I.%I AS\n%s;', r.schema_name, r.relname, pg_get_viewdef(r.oid, true))
                      WHEN r.relkind = 'm' THEN format('CREATE MATERIALIZED VIEW %I.%I AS\n%s;', r.schema_name, r.relname, pg_get_viewdef(r.oid, true))
                      ELSE format('CREATE TABLE %I.%I (\n  %s%s\n);', r.schema_name, r.relname, COALESCE(c.lines, ''),
                                  CASE WHEN k.lines IS NULL THEN '' ELSE E',\n  ' || k.lines END) END AS sql
          FROM relation r CROSS JOIN column_lines c CROSS JOIN constraint_lines k
          UNION ALL
          SELECT 2, 'Index', idx.relname, pg_get_indexdef(i.indexrelid, 0, true) || ';'
          FROM relation r JOIN pg_index i ON i.indrelid = r.oid JOIN pg_class idx ON idx.oid = i.indexrelid
          WHERE NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = i.indexrelid)
          UNION ALL
          SELECT 3, 'Trigger', t.tgname, pg_get_triggerdef(t.oid, true) || ';'
          FROM relation r JOIN pg_trigger t ON t.tgrelid = r.oid WHERE NOT t.tgisinternal
        ) SELECT kind, name, sql FROM statements ORDER BY ord, name""", False),
    "triggers": ("""
        SELECT t.tgname AS name,
               CASE WHEN (t.tgtype & 64) <> 0 THEN 'Instead of' WHEN (t.tgtype & 2) <> 0 THEN 'Before' ELSE 'After' END AS timing,
               concat_ws(', ', CASE WHEN (t.tgtype & 4) <> 0 THEN 'Insert' END,
                 CASE WHEN (t.tgtype & 16) <> 0 THEN 'Update' END,
                 CASE WHEN (t.tgtype & 8) <> 0 THEN 'Delete' END,
                 CASE WHEN (t.tgtype & 32) <> 0 THEN 'Truncate' END) AS events,
               CASE WHEN (t.tgtype & 1) <> 0 THEN 'Row' ELSE 'Statement' END AS level,
               p.proname AS function,
               CASE t.tgenabled WHEN 'O' THEN 'Enabled' WHEN 'D' THEN 'Disabled' WHEN 'R' THEN 'Replica' WHEN 'A' THEN 'Always' END AS enabled,
               pg_get_expr(t.tgqual, t.tgrelid) AS condition, pg_get_triggerdef(t.oid) AS def
        FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
        WHERE t.tgrelid = $1::regclass AND NOT t.tgisinternal ORDER BY t.tgname""", False),
    "policies": ("SELECT policyname AS name, permissive AS mode, cmd AS kind, COALESCE(array_to_string(roles, ', '), '') AS roles, COALESCE(qual, '') AS using_expr, COALESCE(with_check, '') AS check_expr FROM pg_policies WHERE schemaname = $1 AND tablename = $2 ORDER BY policyname", True),
    "privileges": ("""
        SELECT grantee, string_agg(privilege_type, ', ' ORDER BY privilege_type) AS privileges,
               grantor, CASE WHEN bool_or(is_grantable = 'YES') THEN 'Yes' ELSE 'No' END AS grantable
        FROM information_schema.role_table_grants
        WHERE table_schema = $1 AND table_name = $2
        GROUP BY grantee, grantor ORDER BY grantee, grantor""", True),
    "partitions": (f"""
        SELECT n.nspname AS schema, c.relname AS name, pg_get_expr(c.relpartbound, c.oid, true) AS bound,
               c.reltuples::bigint AS estimated_rows, {func_pgweb_size_sql(expr="pg_total_relation_size(c.oid)")} AS size,
               COALESCE(ts.spcname, 'pg_default') AS tablespace
        FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace LEFT JOIN pg_tablespace ts ON ts.oid = c.reltablespace
        WHERE i.inhparent = $1::regclass ORDER BY n.nspname, c.relname""", False),    # noqa: S608 - constant SQL, sizes from func_pgweb_size_sql
    "dependencies": ("""
        SELECT DISTINCT kind, name, relationship FROM (
          SELECT 'View'::text AS kind, nv.nspname || '.' || v.relname AS name, 'References this table'::text AS relationship
          FROM pg_depend d JOIN pg_rewrite rw ON rw.oid = d.objid JOIN pg_class v ON v.oid = rw.ev_class
          JOIN pg_namespace nv ON nv.oid = v.relnamespace
          WHERE d.refobjid = $1::regclass AND v.oid <> d.refobjid AND v.relkind IN ('v','m')
          UNION ALL
          SELECT 'Foreign key', con.conrelid::regclass::text || '.' || con.conname, 'References this table'
          FROM pg_constraint con WHERE con.confrelid = $1::regclass
          UNION ALL
          SELECT 'Sequence', ns.nspname || '.' || seq.relname, 'Owned by this table'
          FROM pg_depend d JOIN pg_class seq ON seq.oid = d.objid AND seq.relkind = 'S'
          JOIN pg_namespace ns ON ns.oid = seq.relnamespace
          WHERE d.refobjid = $1::regclass AND d.deptype IN ('a','i')
        ) deps ORDER BY kind, name""", False),
}    # table detail part -> (query, whether it takes ($1 schema, $2 table name) instead of $1 the table's regclass)

async def func_pgweb_detail(*, pool: asyncpg.Pool, table: str, part: str, timeout_sec: int = 30) -> dict:
    """One lazily loaded public-table detail (PGWEB_DETAIL_SQL): its rows."""
    if not table: raise Exception("table is required")
    if part not in PGWEB_DETAIL_SQL: raise Exception(f"invalid part: {part}")
    query, is_by_name = PGWEB_DETAIL_SQL[part]
    args = ("public", table) if is_by_name else (func_pgweb_regclass(table=table),)
    return {"rows": [dict(row) for row in await pool.fetch(query, *args, timeout=timeout_sec)]}

async def func_pgweb_health(*, pool: asyncpg.Pool, long_query_sec: int = 5, idle_transaction_sec: int = 60, top: int = 50, timeout_sec: int = 20) -> dict:
    """The health of the connected database, as far as its login may see (another user's sessions show no query without pg_read_all_stats or pg_monitor): the upgrade check Monitor gives
    for its master (func_monitor_database_upgrade) over its own counters (connections and write load are the server's, which it shares), its queries running over long_query_sec, sessions idle
    in a transaction over idle_transaction_sec, and blocked queries (checkpoints only date the counters). The rest of the server is func_pgweb_server.
    One read-only transaction with a statement timeout, so it never changes or holds up the server."""
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = {int(timeout_sec * 1000)}")
        server = dict(await conn.fetchrow("""
            SELECT current_database() AS database, current_setting('server_version_num')::int AS version_num, host(inet_server_addr()) AS host,
                   (SELECT count(*) FROM pg_stat_activity) AS connections, current_setting('max_connections')::int AS max_connections""", timeout=timeout_sec))
        size_bytes = await conn.fetchval("SELECT pg_database_size(current_database())", timeout=timeout_sec)
        long_queries = await conn.fetch("""
            SELECT datname AS database, usename AS user_name, pid, extract(epoch FROM now() - query_start)::bigint AS running_sec, wait_event_type || ':' || wait_event AS waiting_on, left(query, 500) AS query
            FROM pg_stat_activity WHERE datname = current_database() AND state = 'active' AND pid <> pg_backend_pid() AND query_start < now() - make_interval(secs => $1) ORDER BY query_start LIMIT $2""", long_query_sec, top, timeout=timeout_sec)
        idle_transactions = await conn.fetch("""
            SELECT datname AS database, usename AS user_name, pid, extract(epoch FROM now() - state_change)::bigint AS idle_sec, left(query, 500) AS last_query
            FROM pg_stat_activity WHERE datname = current_database() AND state LIKE 'idle in transaction%' AND state_change < now() - make_interval(secs => $1) ORDER BY state_change LIMIT $2""", idle_transaction_sec, top, timeout=timeout_sec)
        blocked = await conn.fetch("""
            SELECT a.datname AS database, a.pid AS blocked_pid, extract(epoch FROM now() - a.query_start)::bigint AS waiting_sec, b.pid AS blocker_pid, b.usename AS blocker_user, b.state AS blocker_state, left(a.query, 500) AS blocked_query
            FROM pg_stat_activity a CROSS JOIN LATERAL unnest(pg_blocking_pids(a.pid)) AS x(pid) JOIN pg_stat_activity b ON b.pid = x.pid WHERE a.datname = current_database() ORDER BY waiting_sec DESC LIMIT $1""", top, timeout=timeout_sec)
        # checkpoints moved from pg_stat_bgwriter to pg_stat_checkpointer in PostgreSQL 17
        checkpoints = dict(await conn.fetchrow("""
            SELECT num_timed AS timed, num_requested AS requested, buffers_written * current_setting('block_size')::bigint AS written_by_checkpoints_bytes, NULL::bigint AS written_by_queries_bytes, stats_reset FROM pg_stat_checkpointer"""
            if server["version_num"] >= 170000 else """
            SELECT checkpoints_timed AS timed, checkpoints_req AS requested, buffers_checkpoint * current_setting('block_size')::bigint AS written_by_checkpoints_bytes,
                   buffers_backend * current_setting('block_size')::bigint AS written_by_queries_bytes, stats_reset FROM pg_stat_bgwriter""", timeout=timeout_sec))
        # the upgrade check over this database: its own reads, spills and deadlocks since its reset
        stats = dict(await conn.fetchrow("""
            SELECT sum(blks_hit)::bigint AS blks_hit, sum(blks_read)::bigint AS blks_read, sum(temp_bytes)::bigint AS temp_bytes, sum(deadlocks)::bigint AS deadlocks,
                   coalesce(min(stats_reset), $1, pg_postmaster_start_time()) AS stats_reset, extract(epoch FROM now() - coalesce(min(stats_reset), $1, pg_postmaster_start_time()))::float AS stats_age_sec,
                   pg_size_bytes(current_setting('shared_buffers')) AS shared_buffers_bytes, pg_size_bytes(current_setting('work_mem')) AS work_mem_bytes, current_setting('server_version_num')::int AS version_num
            FROM pg_stat_database WHERE datname = current_database()""", checkpoints["stats_reset"], timeout=timeout_sec))    # counters never reset run since the cluster's stats began, which the checkpoint counters' reset dates (a restart keeps them)
        wal = await func_monitor_wal_read(conn=conn, version_num=server["version_num"], timeout_sec=timeout_sec)
    info = {"name": server["database"], "host": server["host"], "size_bytes": size_bytes, "connections": server["connections"], "max_connections": server["max_connections"]}
    upgrade = func_monitor_database_upgrade(info=info, stats=stats, wal=wal)
    for signal in upgrade["signals"]:
        if signal["name"] == "Data size": signal["detail"] = ""    # growth needs the tables' history
        if signal["name"] in ("Connections", "Write load"): signal["detail"] = "whole server"    # shared by every database on it
    upgrade["request"] = (f"PostgreSQL server {server['host'] or 'on a local socket'} needs an upgrade (from Atom PgWeb database health, database {server['database']}, {upgrade['window']}):\n" + "\n".join(f"- {action}" for action in upgrade["actions"])) if upgrade["actions"] else ""
    return {"server": server, "size_bytes": size_bytes, "long_queries": [dict(row) for row in long_queries],
            "idle_transactions": [dict(row) for row in idle_transactions], "blocked": [dict(row) for row in blocked], "upgrade": upgrade,
            "limits": {"long_query_sec": long_query_sec, "idle_transaction_sec": idle_transaction_sec}}

async def func_pgweb_server(*, pool: asyncpg.Pool, long_query_sec: int = 5, top: int = 50, timeout_sec: int = 20) -> dict:
    """The server the connection is on, as far as its login may see: its overview and settings, the login's permissions, every database's counters and connections,
    queries running over long_query_sec in any database, and the roles (every login role for an admin-level login, else its own).
    A database it may not open shows no size; another user's sessions show no query without pg_read_all_stats or pg_monitor. One read-only transaction with a statement timeout."""
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = {int(timeout_sec * 1000)}")
        overview = dict(await conn.fetchrow("""
            SELECT host(inet_server_addr()) AS host, inet_server_port() AS port, current_setting('server_version') AS version, pg_is_in_recovery() AS is_replica,
                   extract(epoch FROM now() - pg_postmaster_start_time())::bigint AS uptime_sec, current_setting('TimeZone') AS time_zone,
                   (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend') AS connections, current_setting('max_connections')::int AS max_connections,
                   (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' AND state = 'active') AS active,
                   (SELECT round(100.0 * sum(blks_hit) / nullif(sum(blks_hit) + sum(blks_read), 0), 2)::float FROM pg_stat_database) AS cache_hit_percent,
                   (SELECT sum(deadlocks)::bigint FROM pg_stat_database) AS deadlocks,
                   (SELECT sum(pg_database_size(datname))::bigint FROM pg_database WHERE NOT datistemplate AND has_database_privilege(datname, 'CONNECT')) AS size_bytes,
                   current_setting('shared_buffers') AS shared_buffers, current_setting('effective_cache_size') AS effective_cache_size, current_setting('work_mem') AS work_mem,
                   current_setting('maintenance_work_mem') AS maintenance_work_mem, current_setting('max_wal_size') AS max_wal_size""", timeout=timeout_sec))
        permissions = dict(await conn.fetchrow("""
            SELECT current_user AS user_name, r.rolsuper AS is_superuser, r.rolcreaterole AS can_create_role, r.rolcreatedb AS can_create_db,
                   (SELECT string_agg(rolname, ', ') FROM pg_roles WHERE rolname IN ('azure_pg_admin', 'rds_superuser', 'cloudsqlsuperuser')
                    AND pg_has_role(current_user, oid, 'member')) AS cloud_admin_role,    -- the admin role of managed Postgres (Azure, AWS RDS, Google Cloud SQL), which grant no superuser
                   coalesce((SELECT pg_has_role(current_user, oid, 'member') FROM pg_roles WHERE rolname = 'pg_monitor'), false) AS can_monitor,
                   coalesce((SELECT pg_has_role(current_user, oid, 'member') FROM pg_roles WHERE rolname = 'pg_read_all_data'), false) AS can_read_all_data,
                   (SELECT count(*) FILTER (WHERE has_database_privilege(datname, 'CONNECT')) FROM pg_database WHERE NOT datistemplate) AS databases_open,
                   (SELECT count(*) FROM pg_database WHERE NOT datistemplate) AS databases_total
            FROM pg_roles r WHERE r.rolname = current_user""", timeout=timeout_sec))
        is_admin = bool(permissions["is_superuser"] or permissions["cloud_admin_role"] or permissions["can_create_role"])
        databases = await conn.fetch("""
            SELECT d.datname AS name, CASE WHEN has_database_privilege(d.datname, 'CONNECT') THEN pg_database_size(d.datname) END AS size_bytes, s.numbackends AS connections,
                   s.xact_commit + s.xact_rollback AS transactions, round(100.0 * s.xact_rollback / nullif(s.xact_commit + s.xact_rollback, 0), 2)::float AS rollback_percent,
                   round(100.0 * s.blks_hit / nullif(s.blks_hit + s.blks_read, 0), 2)::float AS cache_hit_percent, s.deadlocks, s.temp_bytes, age(d.datfrozenxid) AS xid_age
            FROM pg_database d JOIN pg_stat_database s ON s.datid = d.oid WHERE NOT d.datistemplate
            ORDER BY CASE WHEN has_database_privilege(d.datname, 'CONNECT') THEN pg_database_size(d.datname) END DESC NULLS LAST, d.datname""", timeout=timeout_sec)
        connections = await conn.fetch("""
            SELECT coalesce(datname, '(server)') AS database, coalesce(state, CASE WHEN backend_type IS NULL OR backend_type = 'client backend' THEN 'hidden' ELSE 'background' END) AS state, count(*) AS connections
            FROM pg_stat_activity GROUP BY 1, 2 ORDER BY 3 DESC, 1""", timeout=timeout_sec)
        long_queries = await conn.fetch("""
            SELECT datname AS database, usename AS user_name, pid, extract(epoch FROM now() - query_start)::bigint AS running_sec, left(query, 500) AS query
            FROM pg_stat_activity WHERE state = 'active' AND pid <> pg_backend_pid() AND query_start < now() - make_interval(secs => $1) ORDER BY query_start LIMIT $2""", long_query_sec, top, timeout=timeout_sec)
        roles = await conn.fetch("""
            SELECT r.rolname AS name, r.rolsuper AS is_superuser, r.rolcreaterole AS can_create_role, r.rolcreatedb AS can_create_db, nullif(r.rolconnlimit, -1) AS connection_limit,
                   (SELECT string_agg(g.rolname, ', ' ORDER BY g.rolname) FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid WHERE m.member = r.oid) AS member_of
            FROM pg_roles r WHERE r.rolcanlogin AND (r.rolname = current_user OR $1) AND r.rolname !~ '^(pg_|azure_|rds|cloudsql)' ORDER BY r.rolsuper DESC, r.rolcreaterole DESC, r.rolname""", is_admin, timeout=timeout_sec)
    return {"overview": overview, "permissions": {**permissions, "is_admin": is_admin}, "databases": [dict(row) for row in databases], "connections": [dict(row) for row in connections],
            "long_queries": [dict(row) for row in long_queries], "roles": [dict(row) for row in roles], "limits": {"long_query_sec": long_query_sec}}
