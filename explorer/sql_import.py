"""Running an uploaded .sql file against one database (Super Users): all of it or nothing, in one transaction.

The file is never given to psql: its backslash commands could run programs on the PGDAS machine. PGDAS splits the text into
statements with PostgreSQL's own scanner and sends each to the server, and feeds `COPY ... FROM stdin` rows (as pg_dump writes
them) itself, so a file can only do what SQL on that server can do.
"""
import re

from pglast.parser import split

from .pg import PgError

MAX_BYTES = 20 * 1024 * 1024
_COPY = re.compile(r"^COPY\s.+\sFROM\s+stdin\b.*;\s*$", re.IGNORECASE)
_RESTRICT = re.compile(r"^\\(un)?restrict(\s|$)")                 # pg_dump's guard lines for psql; nothing to do here
_COMMENTS = re.compile(r"\A(\s+|--[^\n]*\n?|/\*.*?\*/)*", re.DOTALL)
_TRANSACTION = re.compile(r"(BEGIN|COMMIT|END|ROLLBACK|ABORT|START|SAVEPOINT|RELEASE|PREPARE\s+TRANSACTION)\b", re.IGNORECASE)
_REMOVES = re.compile(r"(DROP|TRUNCATE|DELETE)\b|ALTER\s[^;]*\sDROP\s", re.IGNORECASE)


def _statements(text):
    if not text.strip():
        return []
    try:
        return split(text)                       # the full parser: nothing is silently left out
    except Exception as error:
        found = re.search(r"(?m)^\\\S+", text)
        if found:
            raise PgError(f"This file uses the psql command {found.group(0)}, which cannot run here. Export it as plain SQL without it.")
        raise PgError(f"The file is not valid SQL: {error}")


def parse(data):
    """The file as [(statement, COPY rows or None)]; raises PgError for what cannot be imported."""
    if len(data) > MAX_BYTES:
        raise PgError("That file is larger than 20 MB. Use psql for it.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise PgError("The file is not UTF-8 text. A .dump backup is restored from the Backups page.")
    if "\x00" in text:
        raise PgError("This is not a plain SQL file.")
    found, pending, rows, copy_from = [], [], None, None
    for line in text.replace("\r\n", "\n").split("\n"):
        if rows is not None:
            if line == "\\.":
                found.append((copy_from, "".join(rows)))
                rows = None
            else:
                rows.append(line + "\n")
        elif _COPY.match(line):
            found += [(s, None) for s in _statements("\n".join(pending))]
            pending, rows, copy_from = [], [], line.rstrip().rstrip(";")
        elif not _RESTRICT.match(line):
            pending.append(line)
    if rows is not None:
        raise PgError("The file ends in the middle of the rows of a COPY. It may be incomplete.")
    found += [(s, None) for s in _statements("\n".join(pending))]
    found = [(s, r) for s, r in found if _COMMENTS.sub("", s).strip()]
    for statement, _ in found:
        body = _COMMENTS.sub("", statement)
        if body.startswith("\\"):                                      # a psql command: PostgreSQL itself does not know it
            raise PgError(f"This file uses the psql command {body.split()[0]}, which cannot run here. Export it as plain SQL without it.")
        if _TRANSACTION.match(_COMMENTS.sub("", statement)):
            raise PgError("Remove BEGIN, COMMIT and ROLLBACK from the file: PGDAS runs it as one transaction, all or nothing.")
    if not found:
        raise PgError("There is no SQL in this file.")
    return found


def summary(statements):
    kinds, removes = {}, 0
    for statement, rows in statements:
        words = _COMMENTS.sub("", statement).split()
        kind = words[0].upper()
        if kind in ("CREATE", "ALTER", "DROP") and len(words) > 1:
            kind += " " + words[1].upper().strip("(;")
        kinds[kind] = kinds.get(kind, 0) + 1
        removes += bool(_REMOVES.match(_COMMENTS.sub("", statement)))
    return {"statements": len(statements), "kinds": sorted(kinds.items(), key=lambda k: -k[1])[:12], "removes": removes}


def run(conn, statements):
    """Every statement in the open transaction; the caller commits or rolls back."""
    conn.execute("SET LOCAL statement_timeout = '600s'")
    for number, (statement, rows) in enumerate(statements, 1):
        try:
            with conn.cursor() as cursor:
                if rows is None:
                    cursor.execute(statement)
                else:
                    with cursor.copy(statement) as copy:
                        copy.write(rows)
        except Exception as error:
            shown = " ".join(_COMMENTS.sub("", statement).split())[:120]
            raise PgError(f"Statement {number} failed, nothing was imported: {str(error).strip()[:400]}  [{shown}]")
