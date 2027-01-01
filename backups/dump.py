"""Run pg_dump and pg_restore for saved servers. The password goes to the tools through the environment, never on the
command line or into the audit log."""
import os
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from psycopg import sql
from django.utils import timezone

from audit.models import record
from explorer import pg
from explorer.pg import PgError

from . import offsite
from .models import Backup

DUMP_TIMEOUT = 6 * 3600
RESTORE_WORD = "RESTORE"
PATTERN = re.compile(r'[A-Za-z0-9_$.*?"\-]{1,200}')
MAX_PATTERNS = 50


def tool(name):
    """Full path of a PostgreSQL client tool: PGDAS_PG_BIN first, then PATH."""
    exe = name + (".exe" if os.name == "nt" else "")
    if settings.PG_BIN:
        candidate = Path(settings.PG_BIN) / exe
        if candidate.is_file():
            return str(candidate)
        raise PgError(f"{exe} was not found in PGDAS_PG_BIN ({settings.PG_BIN}).")
    found = shutil.which(name)
    if not found:
        raise PgError(f"{exe} was not found. Install the PostgreSQL client tools or set PGDAS_PG_BIN to their bin folder.")
    return found


def _environment(server):
    from servers import netpolicy
    from servers import unlock
    from django.conf import settings
    env = dict(os.environ, PGSSLMODE=server.sslmode, PGCONNECT_TIMEOUT="15")
    if server.kerberos:
        if not settings.KERBEROS:
            raise PgError("Kerberos sign-in is not switched on for this installation (PGDAS_KERBEROS=1 in .env).")
        env["PGKRBSRVNAME"] = server.krb_service            # the ticket or keytab of this machine is used; no password
    else:
        try:
            env["PGPASSWORD"] = server.get_password()       # raises when the password is not saved and the server is locked
        except unlock.SSHLocked as locked:
            raise PgError(str(locked))
    if getattr(server, "ssh_enabled", False):
        return env                                      # through an SSH tunnel (see _run): the SSH server is checked there, not the database host
    try:
        pinned = netpolicy.check(server.host)           # the same rule as every other connection; pg_dump connects to the checked address
    except netpolicy.AddressNotAllowed as error:
        raise PgError(str(error))
    if pinned:
        env["PGHOSTADDR"] = pinned
    return env


def _connection_args(server):
    return ["-h", server.host, "-p", str(server.port), "-U", server.username]


def _patterns(values, label):
    """Names or patterns (one per line or comma separated): letters, digits and _ $ . * ? " - only, so nothing can pass for an option."""
    found = []
    for value in values:
        for part in re.split(r"[\r\n,]+", value or ""):
            part = part.strip()
            if not part:
                continue
            if not PATTERN.fullmatch(part):
                raise PgError(f'"{part[:40]}" is not a valid {label}. Use letters, digits and _ . * ? only, for example public.orders or public.log_*.')
            if part not in found:
                found.append(part)
    if len(found) > MAX_PATTERNS:
        raise PgError(f"Give at most {MAX_PATTERNS} {label}s.")
    return found


def parse_options(schemas=(), tables="", skip_data="", compression="", file_format=""):
    """The options of a backup from what the form sent. Empty means everything, default compression. Raises PgError when invalid."""
    options = {}
    for key, values, label in (("schemas", list(schemas), "schema name"), ("tables", [tables], "table name"), ("skip_data", [skip_data], "table name")):
        found = _patterns(values, label)
        if found:
            options[key] = found
    if str(compression).strip() != "":
        try:
            level = int(str(compression).strip())
        except ValueError:
            level = -1
        if not 0 <= level <= 9:
            raise PgError("Compression must be a number from 0 (none) to 9 (smallest).")
        options["compression"] = level
    if file_format not in ("", "dump", "sql"):
        raise PgError("Choose the file type: .dump or .sql.")
    if file_format == "sql":
        if "compression" in options:
            raise PgError("Compression is for .dump backups; a .sql file is written as plain text.")
        options["format"] = "sql"
    return options


def describe(options):
    """The options in one line for the Backups page; empty for a plain full backup."""
    parts = []
    if options.get("format") == "sql":
        parts.append("SQL script")
    if options.get("schemas"):
        parts.append("only schemas: " + ", ".join(options["schemas"]))
    if options.get("tables"):
        parts.append("only tables: " + ", ".join(options["tables"]))
    if options.get("skip_data"):
        parts.append("without the data of: " + ", ".join(options["skip_data"]))
    if options.get("compression") is not None:
        parts.append(f"compression {options['compression']}")
    return " · ".join(parts)


def _option_args(options):
    """Long options with `=` so a value can never be read as another option."""
    args = [f"--schema={s}" for s in options.get("schemas", [])]
    args += [f"--table={t}" for t in options.get("tables", [])]
    args += [f"--exclude-table-data={d}" for d in options.get("skip_data", [])]
    if options.get("compression") is not None:
        args.append(f"--compress={options['compression']}")
    return args


def _run(args, server, tolerate=False, output=False):
    from servers import tunnel as ssh
    tunnel = None
    environment = _environment(server)
    if getattr(server, "ssh_enabled", False):
        try:
            tunnel = ssh.open_tunnel(server)
        except ssh.SSHError as error:
            raise PgError(str(error))
        args = list(args)
        args[args.index("-h") + 1] = "127.0.0.1"          # pg_dump / pg_restore talk to the local end of the tunnel
        args[args.index("-p") + 1] = str(tunnel.local_port)
    try:
        done = subprocess.run(args, env=environment, capture_output=True, text=True, timeout=DUMP_TIMEOUT,
                              stdin=subprocess.DEVNULL, errors="replace")
    except subprocess.TimeoutExpired:
        raise PgError("The operation took too long and was stopped.")
    except OSError as error:
        raise PgError(str(error))
    finally:
        if tunnel:
            tunnel.close()
    if done.returncode == 1 and tolerate and "errors ignored on restore" in (done.stderr or ""):
        return done.stderr                                          # a partial backup: some objects needed what was left out
    if done.returncode:
        raise PgError((done.stderr or done.stdout or f"exit code {done.returncode}").strip()[-2000:])
    return done.stdout if output else done.stderr


def _file_name(server, database, now, pk, extension="dump"):
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{server.name}_{database}").strip("-")
    return f"{slug}_{now:%Y%m%d-%H%M%S}_{pk}.{extension}"      # the id keeps two backups in the same second apart


def make_backup(server, database, user=None, kind="manual", options=None):
    """Dump one database (or the chosen schemas and tables of it) to a file in the backup folder. Returns the Backup row."""
    now = timezone.now()
    options = options or {}
    backup = Backup.objects.create(server=server, server_name=server.name, database=database, kind=kind, created_by=user, options=options)
    plain = options.get("format") == "sql"
    backup.filename = _file_name(server, database, now, backup.pk, "sql" if plain else "dump")
    backup.save(update_fields=["filename"])
    path = backup.path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _run([tool("pg_dump"), *_connection_args(server), "-d", database, *(("-Fp", "--no-owner", "--no-privileges") if plain else ("-Fc",)), "--no-password", *_option_args(options), "-f", str(path)], server)
        backup.status, backup.size = "ok", path.stat().st_size
    except PgError as error:
        backup.status, backup.error = "failed", str(error)
        path.unlink(missing_ok=True)
        backup.filename = ""
    backup.finished_at = timezone.now()
    backup.save()
    record(user, "backup.create" if kind == "manual" else "backup.scheduled", server,
           f"Backup of {database}" + (f" ({describe(options)})" if options else "") + (f" -> {backup.filename} ({backup.size} bytes)" if backup.status == "ok" else f" failed: {backup.error}"),
           ok=backup.status == "ok")
    offsite.copy(backup, user)
    return backup


_CREATE_TABLE = re.compile(r'^CREATE (?:UNLOGGED |FOREIGN )?TABLE ("(?:[^"]|"")+"|[A-Za-z_][\w$]*)\.')
_TABLE_ENTRY = re.compile(r'\bTABLE(?: DATA)? ("(?:[^"]|"")+"|[A-Za-z_][\w$]*) ')


def _schemas_of_tables(backup):
    """`pg_dump --table` saves the tables but not their schemas. The schemas named in the dump's table of contents, so the restore
    can create them first (public already exists in a new database)."""
    if backup.is_sql:
        with open(backup.path, encoding="utf-8", errors="replace") as script:
            found = {m.group(1) for m in map(_CREATE_TABLE.match, script) if m}
        return sorted(s for s in found if s != "public")
    listing = _run([tool("pg_restore"), "--list", str(backup.path)], backup.server, output=True)
    found = {m.group(1) for line in listing.splitlines() for m in [_TABLE_ENTRY.search(line)] if m}
    return sorted(s for s in found if s != "public" and not s.startswith("pg_"))


IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,62}")
TARGETS = ("new", "empty")
# One line of `pg_restore --list`: "233; 1259 16504 TABLE pgdas_w parent postgres" (a schema has "-" where the schema goes).
TOC_LINE = re.compile(r"^\d+; \d+ \d+ (TABLE DATA|TABLE|SCHEMA|VIEW|MATERIALIZED VIEW|SEQUENCE|FUNCTION|PROCEDURE) (\S+) (.+) (\S+)$")
# Nothing of the person's own in a database: no tables, views, sequences, routines, types, extensions or schemas but public.
EMPTY_CHECK = """SELECT
    (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
       WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f', 'c'))
  + (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema')
  + (SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
       WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema' AND t.typtype IN ('e', 'd', 'r', 'm'))
  + (SELECT count(*) FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname NOT IN ('information_schema', 'public'))
  + (SELECT count(*) FROM pg_extension WHERE extname <> 'plpgsql')"""


def _names(text, label):
    found = []
    for part in re.split(r"[\s,]+", text or ""):
        if part and part not in found:
            if not IDENTIFIER.fullmatch(part):
                raise PgError(f'"{part[:40]}" is not a valid {label}. Use letters, digits and underscores only.')
            found.append(part)
    return found


def parse_restore(target="new", schemas="", structure_only=False, keep_owners=False):
    """What the restore form asked for: where to restore, which schemas only, with or without rows, with or without owners.
    Single tables cannot be picked out of a finished backup (pg_restore leaves their keys and indexes behind): back up "only these
    tables" instead."""
    if target not in TARGETS:
        raise PgError("Choose where to restore: a new database, or an existing empty one.")
    chosen = _names(schemas, "schema name")
    if len(chosen) > MAX_PATTERNS:
        raise PgError(f"Choose at most {MAX_PATTERNS} schemas.")
    return {"target": target, "schemas": chosen, "structure_only": bool(structure_only), "keep_owners": bool(keep_owners)}


def describe_restore(options):
    parts = [f"into {'an existing empty' if options['target'] == 'empty' else 'a new'} database"]
    if options["schemas"]:
        parts.append("only schemas: " + ", ".join(options["schemas"]))
    if options["structure_only"]:
        parts.append("structure only")
    if options["keep_owners"]:
        parts.append("with owners and privileges")
    return " · ".join(parts)

def contents(backup):
    """What a backup file holds, from its table of contents: {schemas, tables [(schema, name, has rows)], views, sequences, routines}."""
    if not backup.available:
        raise PgError("The backup file is not available.")
    if backup.is_sql:
        raise PgError("This backup is a .sql script: download it and open it to see what it holds.")
    listing = _run([tool("pg_restore"), "--list", str(backup.path)], backup.server, output=True)
    schemas, tables, data, views, sequences, routines = set(), set(), set(), [], [], 0
    for line in listing.splitlines():
        found = TOC_LINE.match(line)
        if not found:
            continue
        kind, schema, name, _owner = found.groups()
        if kind == "SCHEMA":
            schemas.add(name)
            continue
        schemas.add(schema)
        if kind == "TABLE":
            tables.add((schema, name))
        elif kind == "TABLE DATA":
            data.add((schema, name))
        elif kind in ("VIEW", "MATERIALIZED VIEW"):
            views.append((schema, name))
        elif kind == "SEQUENCE":
            sequences.append((schema, name))
        else:
            routines += 1
    return {"schemas": sorted(schemas), "tables": [(s, t, (s, t) in data) for s, t in sorted(tables)], "views": sorted(views),
            "sequences": sorted(sequences), "routines": routines}


def _check_empty(server, name):
    try:
        with pg.connect(server, name) as conn:
            busy = conn.execute(EMPTY_CHECK).fetchone()[0]
    except PgError as error:
        raise PgError(f'The database "{name}" could not be opened: {error}')
    if busy:
        raise PgError(f'The database "{name}" is not empty ({busy} object{"s" if busy != 1 else ""} of its own). Restore only goes into a new database or an empty one, so nothing is overwritten.')


def _check_selection(backup, options):
    """Refuse a choice the backup cannot satisfy (pg_restore would quietly restore nothing)."""
    held = contents(backup)
    missing = [s for s in options["schemas"] if s not in held["schemas"]]
    if missing:
        raise PgError("This backup does not hold: " + ", ".join(missing) + ". Open Contents to see what it holds.")


def restore_backup(backup, new_name, user, options=None):
    """Restore into a NEW database, or into an existing EMPTY one, so nothing existing is overwritten. `options` is from parse_restore."""
    options = options or parse_restore()
    if not backup.available:
        raise PgError("The backup file is not available.")
    server = backup.server
    if server is None:
        raise PgError("The server of this backup is no longer saved.")
    if not IDENTIFIER.fullmatch(new_name or ""):
        raise PgError("Give the database a plain name: letters, digits and underscores, not starting with a digit.")
    if backup.is_sql and (options["schemas"] or options["structure_only"] or options["keep_owners"]):
        raise PgError("A .sql backup is restored as a whole, without owners. For those choices make a .dump backup.")
    selection = bool(options["schemas"])
    if selection:
        _check_selection(backup, options)
    if options["target"] == "empty":
        _check_empty(server, new_name)
    else:
        with pg.connect_maintenance(server, avoid=new_name, writable=True) as conn:
            if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (new_name,)).fetchone():
                raise PgError(f'The database "{new_name}" already exists. Pick another name, or restore into an existing empty database.')
            conn.execute(f'CREATE DATABASE "{new_name}"')
    # A full backup must restore without a single error. One that left things out, or a restore of only some of it, may name what is
    # missing (a foreign key to a table that was not restored, a trigger's function in a schema that was not saved), so there errors are
    # only reported.
    tolerant = backup.partial or selection
    base = [tool("pg_restore"), *_connection_args(server), "-d", new_name, "--no-password"]
    if not options["keep_owners"]:
        base += ["--no-owner", "--no-privileges"]
    if options["structure_only"]:
        base.append("--schema-only")
    if backup.is_sql:
        base = [tool("psql"), *_connection_args(server), "-d", new_name, "--no-password", "-X", "-q"]
        if not tolerant:
            base += ["-v", "ON_ERROR_STOP=1", "--single-transaction"]
    elif not tolerant:
        base.append("--exit-on-error")
        if options["target"] == "empty":
            base.append("--single-transaction")                 # an empty database that fails stays as empty as it was
    try:
        if selection or (backup.options.get("tables") and not backup.options.get("schemas")):
            wanted = options["schemas"] if selection else _schemas_of_tables(backup)           # neither tool creates the schema of a single table
            with pg.connect_rw(server, new_name) as conn:
                for schema in dict.fromkeys(wanted):
                    if schema != "public":
                        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema.strip('"').replace('""', '"'))))
                conn.commit()
        runs = [["-f", str(backup.path)]] if backup.is_sql else [[str(backup.path)]]
        if selection:
            runs = [[f"--schema={s}", str(backup.path)] for s in options["schemas"]]
        warnings = "\n".join(_run([*base, *run], server, tolerate=tolerant) or "" for run in runs)
    except PgError as error:
        if options["target"] == "new":
            with pg.connect_maintenance(server, avoid=new_name, writable=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{new_name}" WITH (FORCE)')
        record(user, "backup.restore", server, f"Restore of backup #{backup.pk} ({describe_restore(options)}) into {new_name} failed: {error}", ok=False)
        raise
    record(user, "backup.restore", server, f"Restored backup #{backup.pk} ({backup.database}) into {'existing empty' if options['target'] == 'empty' else 'new'} database {new_name}"
           + (f" ({describe_restore(options)})" if options != parse_restore(options["target"]) else ""))
    return warnings.strip()


def delete_backup(backup, user):
    offsite.remove(backup)
    if backup.path:
        backup.path.unlink(missing_ok=True)
    record(user, "backup.delete", backup.server, f"Deleted backup #{backup.pk} of {backup.database}")
    backup.delete()


def apply_retention(schedule):
    """Keep only the newest `keep` good scheduled backups of the schedule's database; older files are deleted."""
    good = Backup.objects.filter(server=schedule.server, database=schedule.database, kind="scheduled", status="ok")
    for old in list(good)[schedule.keep:]:
        offsite.remove(old)
        if old.path:
            old.path.unlink(missing_ok=True)
        old.delete()


def due(schedule, now=None):
    now = now or timezone.now()
    return schedule.enabled and (schedule.last_run is None or schedule.last_run + timedelta(hours=schedule.every_hours) <= now)


def run_due(now=None):
    """Run every schedule that is due. Returns the Backup rows made."""
    from .models import BackupSchedule
    if offsite.enabled():                                                # copies that failed earlier get another try
        for backup in Backup.objects.filter(status="ok").exclude(copy_error="")[:5]:
            offsite.copy(backup)
    made = []
    for schedule in BackupSchedule.objects.select_related("server"):
        if not due(schedule, now):
            continue
        backup = make_backup(schedule.server, schedule.database, None, "scheduled", schedule.options)
        schedule.last_run = timezone.now()
        schedule.save(update_fields=["last_run"])
        if backup.status == "ok":
            apply_retention(schedule)
        made.append(backup)
    return made
