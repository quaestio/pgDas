"""Search one server for a name: tables, views, columns, functions and so on, in every database the person may read.

Read-only and light: only the catalogs are read (names, never rows), one short connection per database, with a limit on the answers
per database and in all, and a time limit for the whole search. What a login may not see in a database is not shown."""
import time

KINDS = {
    "table": "Tables", "view": "Views", "matview": "Materialized views", "sequence": "Sequences", "foreign": "Foreign tables",
    "index": "Indexes", "column": "Columns", "function": "Functions", "procedure": "Procedures", "schema": "Schemas",
}
MIN_LENGTH = 2
MAX_LENGTH = 100
PER_DATABASE = 200                    # answers kept from one database
IN_ALL = 1000                         # answers kept from the whole search
MAX_DATABASES = 100
SECONDS = 40                          # the whole search stops after this long and says so

RELKIND = {"r": "table", "p": "table", "v": "view", "m": "matview", "S": "sequence", "f": "foreign", "i": "index", "I": "index"}
HIDE_SYSTEM = "n.nspname NOT LIKE 'pg\\_%%' AND n.nspname <> 'information_schema'"


def pattern(term):
    """The text to look for as an ILIKE pattern: the person's words, with % and _ taken literally."""
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def clean(term):
    return " ".join((term or "").split())[:MAX_LENGTH]


def find(conn, term, kinds, limit=PER_DATABASE):
    """The matches in the database `conn` is open on, by kind and name: ([{kind, schema, name, parent, ...}], True when one kind hit `limit`)."""
    like = pattern(term)
    found, capped = [], False
    wanted_relations = [k for k in ("table", "view", "matview", "sequence", "foreign", "index") if k in kinds]
    if wanted_relations:
        letters = [letter for letter, kind in RELKIND.items() if kind in wanted_relations]
        for schema, name, relkind, parent in conn.execute(
                f"""SELECT n.nspname, c.relname, c.relkind::text, t.relname
                    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    LEFT JOIN pg_index i ON i.indexrelid = c.oid LEFT JOIN pg_class t ON t.oid = i.indrelid
                    WHERE c.relname ILIKE %s AND c.relkind::text = ANY(%s) AND {HIDE_SYSTEM} AND NOT c.relispartition
                      AND has_schema_privilege(n.oid, 'USAGE')
                    ORDER BY c.relname, n.nspname LIMIT %s""", (like, letters, limit)).fetchall():
            found.append({"kind": RELKIND[relkind], "schema": schema, "name": name, "parent": parent or ""})
        capped = capped or len(found) >= limit
    if "column" in kinds:
        before = len(found)
        for schema, table, column, type_name, relkind in conn.execute(
                f"""SELECT n.nspname, c.relname, a.attname, format_type(a.atttypid, a.atttypmod), c.relkind::text
                    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE a.attname ILIKE %s AND a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                      AND {HIDE_SYSTEM} AND has_schema_privilege(n.oid, 'USAGE')
                    ORDER BY a.attname, n.nspname, c.relname LIMIT %s""", (like, limit)).fetchall():
            found.append({"kind": "column", "schema": schema, "name": column, "parent": table, "detail": type_name, "relation": RELKIND[relkind]})
        capped = capped or len(found) - before >= limit
    routines = [k for k in ("function", "procedure") if k in kinds]
    if routines:
        before = len(found)
        letters = ["f" if kind == "function" else "p" for kind in routines]
        for schema, name, prokind, oid, args in conn.execute(
                f"""SELECT n.nspname, p.proname, p.prokind::text, p.oid, pg_get_function_identity_arguments(p.oid)
                    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE p.proname ILIKE %s AND p.prokind::text = ANY(%s) AND {HIDE_SYSTEM} AND has_schema_privilege(n.oid, 'USAGE')
                    ORDER BY p.proname, n.nspname LIMIT %s""", (like, letters, limit)).fetchall():
            found.append({"kind": "procedure" if prokind == "p" else "function", "schema": schema, "name": name, "parent": "", "detail": f"({args})", "oid": oid})
        capped = capped or len(found) - before >= limit
    if "schema" in kinds:
        for (schema,) in conn.execute(
                """SELECT n.nspname FROM pg_namespace n WHERE n.nspname ILIKE %s AND n.nspname NOT LIKE 'pg\\_%%' AND n.nspname <> 'information_schema'
                   AND has_schema_privilege(n.oid, 'USAGE') ORDER BY 1 LIMIT %s""", (like, limit)).fetchall():
            found.append({"kind": "schema", "schema": schema, "name": schema, "parent": ""})
    return found, capped


def search_server(connect, databases, term, kinds, clock=time.monotonic):
    """Look in each of `databases` (names) with `connect(name)`, a context manager that gives a read-only connection.
    Returns {"results": [{database, ...match}], "skipped": [(database, reason)], "stopped": text or "", "searched": count}."""
    started = clock()
    results, skipped, searched, stopped = [], [], 0, ""
    for index, database in enumerate(databases[:MAX_DATABASES]):
        if clock() - started > SECONDS:
            stopped = f"The search stopped after {SECONDS} seconds, with {len(databases) - index} database(s) not searched. Search one database to go on."
            break
        if len(results) >= IN_ALL:
            stopped = f"There are more than {IN_ALL} matches; only the first ones are shown. Use more of the name."
            break
        try:
            with connect(database) as conn:
                matches, capped = find(conn, term, kinds)
        except Exception as error:                          # a database this login cannot open must not stop the others
            skipped.append((database, str(error)[:200]))
            continue
        searched += 1
        for match in matches:
            results.append({"database": database, **match})
        if capped:
            skipped.append((database, f"Only the first {PER_DATABASE} matches of one kind are shown here. Use more of the name."))
    if len(databases) > MAX_DATABASES and not stopped:
        stopped = f"Only the first {MAX_DATABASES} of {len(databases)} databases were searched."
    return {"results": results[:IN_ALL], "skipped": skipped, "stopped": stopped, "searched": searched}
