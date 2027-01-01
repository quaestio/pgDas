"""The Export popup: one or several tables as CSV, JSON or SQL, written into one temporary file (static/export_dialog.js).

One table gives one file. Several tables give a ZIP with a file each for CSV and JSON, and one script for SQL, where the foreign
keys come after all the rows so the order of the tables does not matter. Everything is read in one snapshot.
"""
import csv
import gzip
import io
import json
import re
import tempfile
import zipfile

from django.conf import settings

from . import exporter, pg

SEPARATORS = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}
CONTENTS = ("both", "data", "structure")
COMPRESSIONS = ("none", "zip", "gzip")
SPOOL = 8 * 1024 * 1024                  # bigger than this goes to disk, not memory


def read_options(data):
    """The popup's choices; raises ValueError for anything it does not offer."""
    fmt, separator = data.get("format", "csv"), data.get("separator", "comma")
    contents, compression = data.get("contents", "both"), data.get("compression", "none")
    if fmt not in exporter.FORMATS or separator not in SEPARATORS or contents not in CONTENTS or compression not in COMPRESSIONS:
        raise ValueError("That export was not understood.")
    return {"format": fmt, "separator": SEPARATORS[separator], "contents": contents, "compression": compression,
            "header": data.get("header") == "1", "safe": data.get("safe") == "1", "null": str(data.get("null", ""))[:20]}


def clean_name(name):
    return re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", str(name)).strip(" .")[:100] or "export"


def _ident(name):
    return '"' + name.replace('"', '""') + '"'


class _Table:
    """The rows of one table or view, at most MAX_EXPORT_ROWS of them; `cut` says there were more."""

    def __init__(self, conn, schema, name, number, found):
        self.schema, self.name, self.rows, self.cut = schema, name, 0, False
        self.kind, self.columns = found["relkind"], found["columns"]
        self.constraints, self.indexes, self.counters = found["constraints"], found["indexes"], found["counters"]
        self.conn, self.number = conn, number

    def read(self, columns, as_text):
        limit = int(settings.MAX_EXPORT_ROWS)
        select = ", ".join(f"t.{_ident(c['name'])}" + ("::text" if as_text else "") for c in columns)
        self.rows = 0
        with self.conn.cursor(name=f"pgdas_export_{self.number}") as cursor:
            cursor.itersize = 1000
            cursor.execute(f"SELECT {select} FROM {_ident(self.schema)}.{_ident(self.name)} t LIMIT {limit + 1}")
            for row in cursor:
                if self.rows == limit:
                    self.cut = True
                    break
                self.rows += 1
                yield row


def _csv(table, options):
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=options["separator"])

    def cell(value):
        if value is None:
            return options["null"]
        if options["safe"] and not exporter._NUMBER.match(value):          # a negative number is not a formula
            return exporter.formula_safe(value)
        return value

    def line(values):
        buffer.seek(0)
        buffer.truncate()
        writer.writerow(values)
        return buffer.getvalue()

    if options["header"]:
        yield line([cell(c["name"]) for c in table.columns])
    for row in table.read(table.columns, True):
        yield line([cell(value) for value in row])


def _json(table, options):
    return exporter.stream("json", [c["name"] for c in table.columns], table.read(table.columns, False))


def _inserts(table):
    """INSERT statements that PostgreSQL accepts back: generated columns are left out, ALWAYS identities are overridden."""
    columns = [c for c in table.columns if not c["generated"]]
    if not columns:
        return
    override = " OVERRIDING SYSTEM VALUE" if any(c["identity"] == "a" for c in columns) else ""
    head = (f"INSERT INTO {_ident(table.schema)}.{_ident(table.name)} ({', '.join(_ident(c['name']) for c in columns)})"
            f"{override} VALUES\n")
    batch = []
    for row in table.read(columns, True):
        batch.append("  (" + ", ".join(exporter.sql_literal(value, c["type"]) for value, c in zip(row, columns)) + ")")
        if len(batch) == exporter.BATCH:
            yield head + ",\n".join(batch) + ";\n"
            batch = []
    if batch:
        yield head + ",\n".join(batch) + ";\n"


def _sequences(table):
    """After rows with their own ids, move each serial or identity counter past them."""
    target = f"{_ident(table.schema)}.{_ident(table.name)}"
    for column in table.columns:
        if column["name"] in table.counters:
            yield (f"SELECT setval(pg_get_serial_sequence({exporter.sql_literal(target)}, {exporter.sql_literal(column['name'])}), "
                   f"coalesce(max({_ident(column['name'])}), 1), max({_ident(column['name'])}) IS NOT NULL) FROM {target};\n")


def _script(conn, tables, options):
    structure, data = options["contents"] != "data", options["contents"] != "structure"
    base = [t for t in tables if t.kind in ("r", "p")]
    views = [t for t in tables if t.kind in ("v", "m")]
    later = []
    yield "-- Exported by PGDAS. Custom types, functions and extensions that the tables use are not included.\n\n"
    if structure:
        for schema in sorted({t.schema for t in tables}):
            yield f"CREATE SCHEMA IF NOT EXISTS {_ident(schema)};\n"
        quote = pg.quoter(conn)
        for table in base:
            if table.kind == "p":
                yield f"\n-- {table.schema}.{table.name} is partitioned; it is created here as a plain table.\n"
            yield "\n" + pg.create_table(table.schema, table.name, table.columns, table.constraints, table.indexes, quote, foreign_keys=False) + "\n"
            later += [f"ALTER TABLE {_ident(table.schema)}.{_ident(table.name)} ADD CONSTRAINT {_ident(c['name'])} {c['definition']};\n"
                      for c in table.constraints if c["definition"].startswith("FOREIGN KEY")]
    if data:
        for table in base:
            yield f"\n-- {table.schema}.{table.name}\n"
            yield from _inserts(table)
            yield from _sequences(table)
    if later:
        yield "\n" + "".join(later)
    if structure:
        for view in views:
            yield "\n" + pg.view_ddl(conn, view.schema, view.name).rstrip().rstrip(";") + ";\n"


def build(conn, schema, names, options, base_name):
    """(file object at position 0, file name, content type, rows written, names of tables that were cut off)."""
    found = pg.relations(conn, schema, names)
    tables = [_Table(conn, schema, name, number, found[name]) for number, name in enumerate(names)]
    fmt, compression = options["format"], options["compression"]
    content_type, extension = exporter.FORMATS[fmt]
    if fmt == "sql":
        members = [(f"{base_name}.sql", _script(conn, tables, options))]
    else:
        write = _csv if fmt == "csv" else _json
        members = [(f"{base_name if len(tables) == 1 else clean_name(t.name)}.{extension}", write(t, options)) for t in tables]
    if len(members) > 1:
        compression = "zip"
    out = tempfile.SpooledTemporaryFile(max_size=SPOOL)
    if compression == "zip":
        used = set()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for member, chunks in members:
                while member.lower() in used:
                    member = "_" + member
                used.add(member.lower())
                with archive.open(member, "w", force_zip64=True) as entry:
                    for chunk in chunks:
                        entry.write(chunk.encode())
        filename, content_type = f"{base_name}.zip", "application/zip"
    else:
        member, chunks = members[0]
        target = gzip.GzipFile(filename=member, fileobj=out, mode="wb") if compression == "gzip" else out
        for chunk in chunks:
            target.write(chunk.encode())
        filename = member
        if compression == "gzip":
            target.close()
            filename, content_type = member + ".gz", "application/gzip"
    out.seek(0)
    return out, filename, content_type, sum(t.rows for t in tables), [t.name for t in tables if t.cut]
