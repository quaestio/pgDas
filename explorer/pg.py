"""PostgreSQL access for PGDAS. Everything here runs in a READ ONLY transaction enforced by the server."""
import json
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar

import psycopg
from django.conf import settings
from psycopg import sql

PAGE_SIZE = 50


class PgError(Exception):
    """A database problem worded for the user; never contains the password."""


_target = ContextVar("pgdas_pg_target", default=("", 5432, "", ""))      # (host, port, login, database) of the connection being made
_via = ContextVar("pgdas_pg_via", default="")             # the SSH server the connection goes through, if any
_login = ContextVar("pgdas_pg_login", default="")          # the PostgreSQL login of the connection in use, for the messages below


def _blocked(error, text):
    """The second gate: PostgreSQL itself refused (not enough privilege, or a read-only login). Says so, and whose login it was."""
    state = getattr(error, "sqlstate", None) or getattr(getattr(error, "diag", None), "sqlstate", None)
    login = _login.get()
    who = f"The login \"{login}\" saved for this server" if login else "The login saved for this server"
    if state == "42501":
        return (f"PostgreSQL blocked this: {who} is not allowed to do that ({text}). PGDAS allowed it, but PostgreSQL refused. "
                "Ask a Super User to save a login with more privileges, or to grant it in PostgreSQL.")
    if state == "25006" or "read-only transaction" in text:
        return (f"PostgreSQL blocked this: {who} is read-only ({text}). PGDAS allowed it, but PostgreSQL refused. "
                "Ask a Super User to save a login that can write.")
    return text


def _message(error):
    diag = getattr(error, "diag", None)
    text = (getattr(diag, "message_primary", None) or str(error)).strip()
    if getattr(error, "sqlstate", None) in ("42501", "25006") or getattr(diag, "sqlstate", None) in ("42501", "25006"):
        return _blocked(error, text)
    # "localhost" resolves to several addresses, and psycopg repeats the same failure for each one:
    # keep just the server's reason, e.g. `database "x" does not exist`.
    from .connection_help import friendly
    host, port, user, database = _target.get()
    helped = friendly(text, host=host, port=port, user=user, database=database, via=_via.get())
    if helped:
        return helped
    reason = re.search(r"FATAL:\s*(.*?)(?=\s*(?:Multiple connection attempts|- host:|\n|$))", text)
    return reason.group(1).strip() if reason and "connection failed" in text else text


def _database_unusable(message):
    """True when a connection failed only because that particular database is missing or off limits to this login."""
    return "does not exist" in message or "permission denied for database" in message


def _open(server, dbname):
    from access_control import runtime
    from servers import netpolicy
    server = runtime.execution_server(server, dbname)
    from servers import tunnel as ssh
    from servers import unlock
    if getattr(server, "kerberos", False) and not settings.KERBEROS:
        raise PgError("Kerberos sign-in is not switched on for this installation. The person who runs PGDAS sets PGDAS_KERBEROS=1 in .env, and the machine "
                      "needs a Kerberos ticket or keytab for PGDAS.")
    try:
        password = server.get_password()                   # raises when the password is not saved and the server is locked
    except unlock.SSHLocked as locked:
        raise PgError(str(locked))
    tunnel, host, port, pinned = None, server.host, server.port, ""
    if getattr(server, "ssh_enabled", False):
        try:
            tunnel = ssh.open_tunnel(server)               # the SSH server is checked by the address rule; the PostgreSQL host is its business
        except ssh.SSHError as error:
            raise PgError(str(error))
        host, port = "127.0.0.1", tunnel.local_port
    else:
        try:
            pinned = netpolicy.check(server.host)            # the address that was checked is the address connected to
        except netpolicy.AddressNotAllowed as error:
            raise PgError(str(error))
    _login.set(server.username)
    _target.set((server.host, server.port, server.username, dbname))
    _via.set(f"{server.ssh_host}:{server.ssh_port}" if tunnel else "")
    try:
        conn = psycopg.connect(
            host=host, port=port, dbname=dbname, user=server.username, **({"hostaddr": pinned} if pinned else {}),
            **({"krbsrvname": server.krb_service, "gssencmode": "prefer"} if getattr(server, "kerberos", False) else {"password": password}),
            sslmode=server.sslmode, connect_timeout=10,
            application_name="PGDAS", options=f"-c statement_timeout={int(settings.STATEMENT_TIMEOUT_MS)}",
        )
    except BaseException:
        if tunnel:
            tunnel.close()
        raise
    if tunnel:
        original_close = conn.close

        def close_with_tunnel():
            try:
                original_close()
            finally:
                tunnel.close()
        conn.close = close_with_tunnel
    if runtime.user() and not runtime.is_admin() and not getattr(server, "pgdas_enforced", False):
        try:
            # Check inherited memberships too: a non-superuser login may still SET ROLE to a privileged role.
            dangerous = conn.execute("""WITH RECURSIVE memberships AS (
                SELECT oid FROM pg_roles WHERE rolname = current_user
                UNION SELECT m.roleid FROM pg_auth_members m JOIN memberships p ON m.member = p.oid
            ) SELECT EXISTS(SELECT 1 FROM pg_roles WHERE oid IN (SELECT oid FROM memberships)
                AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))""").fetchone()[0]
            conn.rollback()
            if dangerous:
                raise PgError("Employee execution requires a PostgreSQL login without administrative privileges or privileged role memberships.")
            conn.execute("SET search_path TO pg_catalog, public")
            conn.commit()
        except Exception:
            conn.close()
            raise
    return conn


def _connect_first_usable(server):
    """The server entry has no database to type in, so PGDAS picks one this login can open.

    It tries the saved database (older entries), then the standard `postgres`, a database named after the login
    (PostgreSQL's own default), then `template1`. Only a missing or forbidden database moves on to the next one;
    a wrong password, host or port is reported straight away. If none works, the first reason is shown.
    """
    from access_control import runtime
    assigned = runtime.default_database(server)
    if assigned:
        return _open(server, assigned)
    candidates = list(dict.fromkeys([server.database_name, "postgres", server.username, "template1"]))
    first_reason = None
    for dbname in candidates:
        try:
            return _open(server, dbname)
        except psycopg.Error as error:
            reason = _message(error)
            if not _database_unusable(reason):
                raise PgError(reason)
            first_reason = first_reason or reason
    raise PgError(first_reason)


@contextmanager
def connect(server, database=None):
    """Open a read-only connection. Without `database` PGDAS picks one the login can open; with it, exactly that one
    (this is how the tree opens another database on the same server)."""
    try:
        conn = _connect_first_usable(server) if not database else _open(server, database)
    except psycopg.Error as error:
        raise PgError(_message(error))
    except ValueError as error:
        raise PgError(str(error))
    try:
        conn.read_only = True  # BEGIN READ ONLY: the database itself rejects any write.
        yield conn
    except psycopg.Error as error:
        raise PgError(_message(error))
    finally:
        conn.rollback()
        conn.close()


@contextmanager
def connect_rw(server, database=None):
    """A connection that may change data, used only by the confirmed-delete and re-insert flows (explorer.writes).

    Everything runs in one transaction that is rolled back when the block ends unless the caller commits it first.
    """
    try:
        conn = _connect_first_usable(server) if not database else _open(server, database)
    except psycopg.Error as error:
        raise PgError(_message(error))
    except ValueError as error:
        raise PgError(str(error))
    try:
        conn.read_only = False
        yield conn
    except psycopg.Error as error:
        raise PgError(_message(error))
    finally:
        conn.rollback()
        conn.close()


@contextmanager
def connect_maintenance(server, avoid=None, writable=False):
    """A connection to a database other than `avoid`, for CREATE DATABASE and DROP DATABASE (PostgreSQL will not drop the
    database you are connected to). `writable` gives an autocommit connection, because these statements cannot run inside
    a transaction; otherwise the connection is read-only."""
    last = None
    conn = None
    for dbname in dict.fromkeys(["postgres", "template1", server.database_name, server.username]):
        if not dbname or dbname == avoid:
            continue
        try:
            conn = _open(server, dbname)
            break
        except psycopg.Error as error:
            last = _message(error)
            if not _database_unusable(last):
                raise PgError(last)
    if conn is None:
        raise PgError(last or "No other database could be opened to run this from.")
    try:
        if writable:
            conn.autocommit = True
        else:
            conn.read_only = True
        yield conn
    except psycopg.Error as error:
        raise PgError(_message(error))
    finally:
        if not writable:
            conn.rollback()
        conn.close()


def test_connection(server):
    with connect(server) as conn:
        return conn.execute("SHOW server_version").fetchone()[0]


def server_summary(conn):
    version, user, database = conn.execute("SELECT version(), current_user, current_database()").fetchone()
    return {"version": version, "user": user, "database": database}


def _group(conn, run):
    """Run one group of statistics queries; a group this login may not read (or this version does not have) is left out, not fatal."""
    try:
        with conn.transaction():                      # a savepoint, so a refused query does not spoil the ones after it
            return run()
    except psycopg.Error:
        return None


def server_stats(conn):
    """What the server's own statistics say, for its overview: how long it has run, who is connected, the work done since the counters were reset,
    and the settings that matter most. Every group is optional: it is None when this login may not read it."""
    out = {}

    def basics():
        started, uptime, version, recovery = conn.execute(
            "SELECT pg_postmaster_start_time(), now() - pg_postmaster_start_time(), current_setting('server_version'), pg_is_in_recovery()").fetchone()
        databases, total = conn.execute(
            "SELECT count(*), coalesce(sum(pg_database_size(datname)), 0) FROM pg_database WHERE datallowconn AND NOT datistemplate").fetchone()
        roles = conn.execute("SELECT count(*) FROM pg_roles WHERE rolname !~ '^pg_'").fetchone()[0]
        spaces = conn.execute("SELECT count(*) FROM pg_tablespace").fetchone()[0]
        return {"started": started, "uptime": uptime, "short_version": version, "role": "standby" if recovery else "primary", "databases": databases,
                "size_text": size_text(total), "roles": roles, "tablespaces": spaces}
    out["basics"] = _group(conn, basics)

    def sessions():
        total, active, idle, idle_tx, waiting, longest, oldest = conn.execute(
            """SELECT count(*) FILTER (WHERE backend_type = 'client backend'),
                      count(*) FILTER (WHERE backend_type = 'client backend' AND state = 'active'),
                      count(*) FILTER (WHERE backend_type = 'client backend' AND state = 'idle'),
                      count(*) FILTER (WHERE backend_type = 'client backend' AND state LIKE 'idle in transaction%%'),
                      count(*) FILTER (WHERE backend_type = 'client backend' AND wait_event_type = 'Lock'),
                      max(greatest(0, extract(epoch FROM clock_timestamp() - query_start))) FILTER (WHERE backend_type = 'client backend' AND state = 'active'),
                      max(greatest(0, extract(epoch FROM clock_timestamp() - xact_start))) FILTER (WHERE backend_type = 'client backend')
               FROM pg_stat_activity WHERE pid <> pg_backend_pid()""").fetchone()
        limit = int(conn.execute("SELECT current_setting('max_connections')").fetchone()[0])
        standbys = conn.execute("SELECT count(*) FROM pg_stat_replication").fetchone()[0]
        return {"total": total, "active": active, "idle": idle, "idle_in_transaction": idle_tx, "waiting": waiting, "limit": limit,
                "used_percent": round(total * 100 / limit, 1) if limit else None, "longest_query": longest, "oldest_transaction": oldest, "standbys": standbys}
    out["sessions"] = _group(conn, sessions)

    def work():
        row = conn.execute(
            """SELECT sum(xact_commit), sum(xact_rollback), sum(blks_read), sum(blks_hit), sum(tup_returned), sum(tup_fetched), sum(tup_inserted),
                      sum(tup_updated), sum(tup_deleted), sum(temp_files), sum(temp_bytes), sum(deadlocks), min(stats_reset)
               FROM pg_stat_database WHERE datname IS NOT NULL""").fetchone()
        commit, rollback, read, hit, returned, fetched, inserted, updated, deleted, temp_files, temp_bytes, deadlocks, reset = [
            (float(v) if v is not None and not hasattr(v, "year") else v) for v in row]
        transactions = (commit or 0) + (rollback or 0)
        touched = (read or 0) + (hit or 0)
        return {"commits": int(commit or 0), "rollbacks": int(rollback or 0), "rollback_percent": round((rollback or 0) * 100 / transactions, 2) if transactions else None,
                "cache_hit": round((hit or 0) * 100 / touched, 2) if touched else None, "rows_read": int(returned or 0), "rows_fetched": int(fetched or 0),
                "inserted": int(inserted or 0), "updated": int(updated or 0), "deleted": int(deleted or 0), "temp_files": int(temp_files or 0),
                "temp_size_text": size_text(temp_bytes or 0), "deadlocks": int(deadlocks or 0), "since": reset}
    out["work"] = _group(conn, work)

    def settings():
        names = ["shared_buffers", "work_mem", "maintenance_work_mem", "effective_cache_size", "max_connections", "wal_level", "synchronous_commit",
                 "autovacuum", "track_io_timing", "timezone", "server_encoding", "data_checksums"]
        got = dict(conn.execute("SELECT name, setting || coalesce(' ' || unit, '') FROM pg_settings WHERE name = ANY(%s)", (names,)).fetchall())
        shown = dict(conn.execute("SELECT name, current_setting(name) FROM unnest(%s::text[]) AS name", (names,)).fetchall())
        return [{"name": name, "value": shown.get(name) or got.get(name, "")} for name in names if name in got]
    out["settings"] = _group(conn, settings)
    return out


def list_databases(conn):
    rows = conn.execute(
        """SELECT d.datname, pg_get_userbyid(d.datdba), pg_encoding_to_char(d.encoding), pg_database_size(d.datname),
                  (SELECT count(*) FROM pg_stat_activity a WHERE a.datname = d.datname AND a.pid <> pg_backend_pid())
           FROM pg_database d
           WHERE d.datallowconn AND NOT d.datistemplate AND has_database_privilege(d.datname, 'CONNECT')
           ORDER BY d.datname""").fetchall()
    return [{"name": n, "owner": o, "encoding": e, "size": s, "size_text": size_text(s), "sessions": c} for n, o, e, s, c in rows]


def size_text(size):
    size = float(size or 0)
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


# Objects created by an extension (pg_trgm, PostGIS, ...) are hidden unless "show system objects" is on.
NOT_IN_EXTENSION = """NOT EXISTS (SELECT 1 FROM pg_depend ext WHERE ext.objid = {oid} AND ext.classid = '{catalog}'::regclass
                                     AND ext.deptype = 'e')"""


CATALOG_SCHEMAS = ("information_schema", "pg_catalog")


def schema_rows(conn):
    """The database's own schemas. The system catalogs live under Catalogs, not here."""
    rows = conn.execute(
        """SELECT nspname, pg_get_userbyid(nspowner) FROM pg_namespace
           WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema' ORDER BY 1""").fetchall()
    return [{"name": name, "owner": owner} for name, owner in rows]


def catalog_rows(conn):
    """pg_catalog and information_schema: the built-in system catalogs."""
    rows = conn.execute("SELECT nspname, pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = ANY(%s) ORDER BY 1",
                        (list(CATALOG_SCHEMAS),)).fetchall()
    return [{"name": name, "owner": owner} for name, owner in rows]


def _literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def list_roles(conn, system=False):
    """Login and group roles. Built-in pg_* roles (pg_read_all_data, ...) are hidden unless `system` is on."""
    hide = "" if system else " WHERE r.rolname NOT LIKE 'pg\\_%'"
    rows = conn.execute(
        f"""SELECT r.rolname, r.rolcanlogin, r.rolsuper, r.rolcreatedb, r.rolcreaterole
            FROM pg_roles r{hide} ORDER BY r.rolname""").fetchall()
    return [{"name": n, "login": login, "superuser": sup, "createdb": cdb, "createrole": crole,
             "kind": "superuser" if sup else ("login" if login else "group")} for n, login, sup, cdb, crole in rows]


def role_info(conn, name):
    row = conn.execute(
        """SELECT r.oid::bigint, r.rolname, r.rolsuper, r.rolinherit, r.rolcreaterole, r.rolcreatedb, r.rolcanlogin,
                  r.rolreplication, r.rolbypassrls, r.rolconnlimit, r.rolvaliduntil, shobj_description(r.oid, 'pg_authid')
           FROM pg_roles r WHERE r.rolname = %s""", (name,)).fetchone()
    if row is None:
        raise PgError(f"Role {name} was not found.")
    oid, name, sup, inherit, createrole, createdb, login, replication, bypass, limit, until, comment = row
    member_of = [r[0] for r in conn.execute(
        "SELECT pg_get_userbyid(roleid) FROM pg_auth_members WHERE member = %s ORDER BY 1", (oid,))]
    members = [r[0] for r in conn.execute(
        "SELECT pg_get_userbyid(member) FROM pg_auth_members WHERE roleid = %s ORDER BY 1", (oid,))]
    return {"name": name, "superuser": sup, "inherit": inherit, "createrole": createrole, "createdb": createdb,
            "login": login, "replication": replication, "bypassrls": bypass, "connection_limit": limit,
            "valid_until": until.isoformat(sep=" ", timespec="seconds") if until else "", "comment": comment or "",
            "member_of": member_of, "members": members}


def role_ddl(conn, name):
    """CREATE ROLE (without any password, which PGDAS never reads) plus its group memberships."""
    info = role_info(conn, name)
    flag = lambda on, word: word if on else "NO" + word
    options = [flag(info["superuser"], "SUPERUSER"), flag(info["createdb"], "CREATEDB"), flag(info["createrole"], "CREATEROLE"),
               flag(info["inherit"], "INHERIT"), flag(info["login"], "LOGIN"), flag(info["replication"], "REPLICATION"),
               flag(info["bypassrls"], "BYPASSRLS")]
    if info["connection_limit"] >= 0:
        options.append(f"CONNECTION LIMIT {info['connection_limit']}")
    if info["valid_until"]:
        options.append(f"VALID UNTIL {_literal(info['valid_until'])}")
    quoted = _quote(conn, name)
    statements = [f"CREATE ROLE {quoted} WITH\n    " + "\n    ".join(options) + ";"]
    statements += [f"GRANT {_quote(conn, parent)} TO {quoted};" for parent in info["member_of"]]
    return "\n".join(statements)


def list_tablespaces(conn):
    rows = conn.execute(
        """SELECT t.spcname, pg_get_userbyid(t.spcowner), pg_tablespace_location(t.oid),
                  CASE WHEN has_tablespace_privilege(t.oid, 'CREATE') OR t.oid IN (1663, 1664)
                       THEN pg_tablespace_size(t.oid) END
           FROM pg_tablespace t ORDER BY t.spcname""").fetchall()
    return [{"name": n, "owner": o, "location": loc or "", "size_text": size_text(size) if size is not None else "—"}
            for n, o, loc, size in rows]


def tablespace_info(conn, name):
    found = [t for t in list_tablespaces(conn) if t["name"] == name]
    if not found:
        raise PgError(f"Tablespace {name} was not found.")
    options = conn.execute("SELECT spcoptions FROM pg_tablespace WHERE spcname = %s", (name,)).fetchone()[0] or []
    comment = conn.execute("SELECT shobj_description(oid, 'pg_tablespace') FROM pg_tablespace WHERE spcname = %s", (name,)).fetchone()[0]
    return dict(found[0], options=list(options), comment=comment or "")


def tablespace_ddl(conn, name):
    info = tablespace_info(conn, name)
    if info["name"] in ("pg_default", "pg_global"):
        return f"-- {info['name']} is built into PostgreSQL and has no CREATE TABLESPACE statement."
    ddl = f"CREATE TABLESPACE {_quote(conn, name)}\n    OWNER {_quote(conn, info['owner'])}\n    LOCATION {_literal(info['location'])}"
    if info["options"]:
        ddl += "\n    WITH (" + ", ".join(info["options"]) + ")"
    return ddl + ";"


def list_extensions(conn):
    rows = conn.execute(
        """SELECT e.extname, e.extversion, n.nspname, a.comment
           FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
           LEFT JOIN pg_available_extensions a ON a.name = e.extname ORDER BY e.extname""").fetchall()
    return [{"name": n, "version": v, "schema": s, "comment": c or ""} for n, v, s, c in rows]


def extension_info(conn, name):
    row = conn.execute(
        """SELECT e.extname, e.extversion, n.nspname, pg_get_userbyid(e.extowner), e.extrelocatable,
                  a.default_version, a.comment
           FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
           LEFT JOIN pg_available_extensions a ON a.name = e.extname WHERE e.extname = %s""", (name,)).fetchone()
    if row is None:
        raise PgError(f"Extension {name} is not installed in this database.")
    name, version, schema, owner, relocatable, default, comment = row
    return {"name": name, "version": version, "schema": schema, "owner": owner, "relocatable": relocatable,
            "default_version": default or "", "update_available": bool(default and default != version), "comment": comment or ""}


def extension_ddl(conn, name):
    info = extension_info(conn, name)
    return f"CREATE EXTENSION {_quote(conn, name)}\n    WITH SCHEMA {_quote(conn, info['schema'])}\n    VERSION {_literal(info['version'])};"


EVENT_STATES = {"O": "enabled", "D": "disabled", "R": "enabled (replica)", "A": "enabled (always)"}


def list_event_triggers(conn):
    rows = conn.execute(
        """SELECT t.evtname, t.evtevent, pg_get_userbyid(t.evtowner), pn.nspname, p.proname, t.evtenabled::text, t.evttags
           FROM pg_event_trigger t JOIN pg_proc p ON p.oid = t.evtfoid JOIN pg_namespace pn ON pn.oid = p.pronamespace
           ORDER BY t.evtname""").fetchall()
    return [{"name": n, "event": ev, "owner": o, "function": f"{ns}.{fn}", "state": EVENT_STATES.get(en, en), "tags": list(tags or [])}
            for n, ev, o, ns, fn, en, tags in rows]


def event_trigger_info(conn, name):
    found = [t for t in list_event_triggers(conn) if t["name"] == name]
    if not found:
        raise PgError(f"Event trigger {name} was not found.")
    return found[0]


def event_trigger_ddl(conn, name):
    info = event_trigger_info(conn, name)
    ddl = f"CREATE EVENT TRIGGER {_quote(conn, name)} ON {info['event']}"
    if info["tags"]:
        ddl += "\n    WHEN TAG IN (" + ", ".join(_literal(tag) for tag in info["tags"]) + ")"
    ddl += f"\n    EXECUTE FUNCTION {info['function']}();"
    if info["state"] == "disabled":
        ddl += f"\nALTER EVENT TRIGGER {_quote(conn, name)} DISABLE;"
    return ddl


def list_publications(conn):
    rows = conn.execute(
        """SELECT p.pubname, pg_get_userbyid(p.pubowner), p.puballtables,
                  (SELECT count(*) FROM pg_publication_tables t WHERE t.pubname = p.pubname)
           FROM pg_publication p ORDER BY p.pubname""").fetchall()
    return [{"name": n, "owner": o, "all_tables": a, "table_count": c} for n, o, a, c in rows]


def publication_info(conn, name):
    row = conn.execute(
        """SELECT p.oid::bigint, p.pubname, pg_get_userbyid(p.pubowner), p.puballtables, p.pubinsert, p.pubupdate,
                  p.pubdelete, p.pubtruncate, obj_description(p.oid, 'pg_publication')
           FROM pg_publication p WHERE p.pubname = %s""", (name,)).fetchone()
    if row is None:
        raise PgError(f"Publication {name} was not found.")
    oid, name, owner, all_tables, ins, upd, dele, trunc, comment = row
    publishes = [word for word, on in (("insert", ins), ("update", upd), ("delete", dele), ("truncate", trunc)) if on]
    tables = [f"{s}.{t}" for s, t in conn.execute(
        "SELECT schemaname, tablename FROM pg_publication_tables WHERE pubname = %s ORDER BY 1, 2", (name,))]
    schemas = []
    if conn.execute("SELECT to_regclass('pg_catalog.pg_publication_namespace') IS NOT NULL").fetchone()[0]:   # PostgreSQL 15+
        schemas = [r[0] for r in conn.execute(
            """SELECT n.nspname FROM pg_publication_namespace pn JOIN pg_namespace n ON n.oid = pn.pnnspid
               WHERE pn.pnpubid = %s ORDER BY 1""", (oid,))]
    return {"name": name, "owner": owner, "all_tables": all_tables, "publishes": publishes, "tables": tables,
            "schemas": schemas, "comment": comment or ""}


def publication_ddl(conn, name):
    info = publication_info(conn, name)
    quoted = _quote(conn, name)
    if info["all_tables"]:
        target = "FOR ALL TABLES"
    else:
        parts = []
        # A schema publication lists all that schema's tables in pg_publication_tables; don't repeat them as TABLEs.
        tables = [t for t in info["tables"] if t.split(".", 1)[0] not in info["schemas"]]
        if tables:
            parts.append("TABLE " + ", ".join(".".join(_quote(conn, piece) for piece in t.split(".", 1)) for t in tables))
        if info["schemas"]:
            parts.append("TABLES IN SCHEMA " + ", ".join(_quote(conn, s) for s in info["schemas"]))
        target = "FOR " + ", ".join(parts) if parts else ""
    ddl = f"CREATE PUBLICATION {quoted}" + (f"\n    {target}" if target else "")
    return ddl + f"\n    WITH (publish = {_literal(', '.join(info['publishes']))});"


def relation_info(conn, schema, name, kinds=("r", "p", "v", "m", "S")):
    """Owner, kind, size and comment of a table, view, materialized view or sequence."""
    row = conn.execute(
        """SELECT pg_get_userbyid(c.relowner), c.relkind::text, CASE WHEN c.reltuples < 0 THEN NULL ELSE c.reltuples::bigint END,
                  pg_total_relation_size(c.oid), obj_description(c.oid, 'pg_class'), c.relispopulated
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relname = %s AND c.relkind = ANY(%s)""", (schema, name, list(kinds))).fetchone()
    if row is None:
        raise PgError(f"{schema}.{name} was not found.")
    owner, kind, estimate, size, comment, populated = row
    info = {"owner": owner, "kind": KINDS[kind], "relkind": kind, "estimate": estimate, "size_text": size_text(size),
            "comment": comment or "", "populated": populated, "partition_key": "", "strategy": "", "parent": None, "bound": ""}
    if kind in ("r", "p"):
        place = conn.execute(
            """SELECT pg_get_partkeydef(c.oid), pt.partstrat::text, pn.nspname, pc.relname, pg_get_expr(c.relpartbound, c.oid)
               FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               LEFT JOIN pg_partitioned_table pt ON pt.partrelid = c.oid
               LEFT JOIN pg_inherits i ON i.inhrelid = c.oid AND c.relispartition
               LEFT JOIN pg_class pc ON pc.oid = i.inhparent LEFT JOIN pg_namespace pn ON pn.oid = pc.relnamespace
               WHERE n.nspname = %s AND c.relname = %s""", (schema, name)).fetchone()
        if place:
            key, strategy, parent_schema, parent_name, bound = place
            info["partition_key"] = key or ""
            info["strategy"] = {"r": "range", "l": "list", "h": "hash"}.get(strategy, "")
            info["parent"] = {"schema": parent_schema, "name": parent_name} if parent_name else None
            info["bound"] = bound or ""
    return info


def table_partitions(conn, schema, name):
    """The partitions directly under a partitioned table, with their bounds."""
    rows = conn.execute(
        """SELECT cn.nspname, c.relname, pg_get_expr(c.relpartbound, c.oid), c.relkind::text,
                  CASE WHEN c.reltuples < 0 THEN NULL ELSE c.reltuples::bigint END, pg_total_relation_size(c.oid), pg_get_partkeydef(c.oid)
           FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhparent JOIN pg_namespace pn ON pn.oid = p.relnamespace
           JOIN pg_class c ON c.oid = i.inhrelid JOIN pg_namespace cn ON cn.oid = c.relnamespace
           WHERE pn.nspname = %s AND p.relname = %s AND c.relispartition
           ORDER BY (pg_get_expr(c.relpartbound, c.oid) = 'DEFAULT'), pg_get_expr(c.relpartbound, c.oid), c.relname""", (schema, name)).fetchall()
    return [{"schema": s, "name": n, "bound": bound, "default": bound == "DEFAULT", "partitioned": kind == "p", "key": key or "",
             "estimate": estimate, "size_text": size_text(size)} for s, n, bound, kind, estimate, size, key in rows]


def table_info(conn, schema, table):
    try:
        return relation_info(conn, schema, table, kinds=("r", "p"))
    except PgError:
        raise PgError(f"Table {schema}.{table} was not found.")


CONSTRAINT_TYPES = {"p": "PRIMARY KEY", "f": "FOREIGN KEY", "u": "UNIQUE", "c": "CHECK", "x": "EXCLUDE", "t": "TRIGGER"}


def table_constraints(conn, schema, table):
    rows = conn.execute(
        """SELECT k.conname, k.contype, pg_get_constraintdef(k.oid)
           FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relname = %s
             AND k.contype <> 'n'  -- PostgreSQL 18 records NOT NULL as a constraint; the Columns tab already shows it
           ORDER BY (k.contype = 'p') DESC, k.conname""", (schema, table)).fetchall()
    return [{"name": name, "type": CONSTRAINT_TYPES.get(kind, kind), "definition": definition} for name, kind, definition in rows]


def table_indexes(conn, schema, table):
    rows = conn.execute(
        """SELECT i.relname, pg_get_indexdef(i.oid), x.indisunique, x.indisprimary
           FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_class c ON c.oid = x.indrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relname = %s
           ORDER BY x.indisprimary DESC, i.relname""", (schema, table)).fetchall()
    return [{"name": name, "definition": definition, "unique": unique, "primary": primary}
            for name, definition, unique, primary in rows]


SERIAL_TYPES = {"smallint": "smallserial", "integer": "serial", "bigint": "bigserial"}


def _quote(conn, name):
    return conn.execute("SELECT quote_ident(%s)", (name,)).fetchone()[0]


def table_ddl(conn, schema, table, foreign_keys=True):
    """A readable CREATE TABLE for a table, rebuilt from the catalogs (PostgreSQL has no built-in for this)."""
    table_info(conn, schema, table)  # raises PgError when missing
    return create_table(schema, table, table_columns(conn, schema, table), table_constraints(conn, schema, table),
                        table_indexes(conn, schema, table), lambda name: _quote(conn, name), foreign_keys)


def create_table(schema, table, columns, constraints, indexes, q, foreign_keys=True):
    """The CREATE TABLE text from catalog rows already read; `q` quotes an identifier."""
    lines = []
    for column in columns:
        column_type, default = column["type"], column["default"]
        serial = SERIAL_TYPES.get(column_type)
        if serial and re.fullmatch(
                r"nextval\('(?:[\w\"]+\.)?\"?" + re.escape(f"{table}_{column['name']}_seq") + r"\"?'::regclass\)", default):
            column_type, default = serial, ""  # a serial column: its sequence is created with it
        line = f"    {q(column['name'])} {column_type}"
        if column["identity"]:
            line += " GENERATED " + ("ALWAYS" if column["identity"] == "a" else "BY DEFAULT") + " AS IDENTITY"
        elif column["generated"]:
            line += f" GENERATED ALWAYS AS ({default}) " + ("STORED" if column["generated"] == "s" else "VIRTUAL")
        elif default:
            line += f" DEFAULT {default}"
        if not column["nullable"]:
            line += " NOT NULL"
        lines.append(line)
    lines += [f"    CONSTRAINT {q(c['name'])} {c['definition']}" for c in constraints
              if foreign_keys or not c["definition"].startswith("FOREIGN KEY")]
    statements = [f"CREATE TABLE {q(schema)}.{q(table)} (\n" + ",\n".join(lines) + "\n);"]
    # Indexes that back a constraint are already part of the CREATE TABLE above.
    owned = {c["name"] for c in constraints}
    statements += [index["definition"] + ";" for index in indexes
                   if not index["primary"] and index["name"] not in owned]
    return "\n\n".join(statements)


def quoter(conn):
    """quote_ident without a round trip for every name: PostgreSQL's reserved words are read once."""
    reserved = {row[0] for row in conn.execute("SELECT word FROM pg_get_keywords() WHERE catcode <> 'U'").fetchall()}
    return lambda name: name if re.fullmatch(r"[a-z_][a-z0-9_]*", name) and name not in reserved else '"' + name.replace('"', '""') + '"'


def relations(conn, schema, names):
    """Kind, columns, constraints, indexes and counter columns of many tables and views, in four queries however many there are
    (one query per table is very slow on a far-away server)."""
    names = list(names)
    found = {name: {"relkind": kind, "columns": [], "constraints": [], "indexes": [], "counters": set()} for name, kind in conn.execute(
        """SELECT c.relname, c.relkind::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relname = ANY(%s) AND c.relkind IN ('r', 'p', 'v', 'm')""", (schema, names)).fetchall()}
    for name in names:
        if name not in found:
            raise PgError(f"{schema}.{name} was not found.")
    for table, n, t, nullable, default, identity, generated, counter in conn.execute(
            """SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
                      pg_get_expr(d.adbin, d.adrelid), a.attidentity::text, a.attgenerated::text,
                      pg_get_serial_sequence(format('%%I.%%I', n.nspname, c.relname), a.attname) IS NOT NULL
               FROM pg_attribute a
               JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
               LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
               WHERE n.nspname = %s AND c.relname = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped
               ORDER BY c.relname, a.attnum""", (schema, names)).fetchall():
        found[table]["columns"].append({"name": n, "type": t, "nullable": nullable, "default": default or "", "identity": identity, "generated": generated})
        if counter:
            found[table]["counters"].add(n)
    for table, name, kind, definition in conn.execute(
            """SELECT c.relname, k.conname, k.contype::text, pg_get_constraintdef(k.oid)
               FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = %s AND c.relname = ANY(%s) AND k.contype <> 'n'
               ORDER BY c.relname, (k.contype = 'p') DESC, k.conname""", (schema, names)).fetchall():
        found[table]["constraints"].append({"name": name, "type": CONSTRAINT_TYPES.get(kind, kind), "definition": definition})
    for table, name, definition, unique, primary in conn.execute(
            """SELECT c.relname, i.relname, pg_get_indexdef(i.oid), x.indisunique, x.indisprimary
               FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_class c ON c.oid = x.indrelid
               JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = %s AND c.relname = ANY(%s)
               ORDER BY c.relname, x.indisprimary DESC, i.relname""", (schema, names)).fetchall():
        found[table]["indexes"].append({"name": name, "definition": definition, "unique": unique, "primary": primary})
    return found


def list_schemas(conn):
    rows = conn.execute(
        "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema' ORDER BY 1"
    ).fetchall()
    return [row[0] for row in rows]


KINDS = {"r": "table", "p": "partitioned table", "v": "view", "m": "materialized view", "f": "foreign table", "S": "sequence"}


def list_tables(conn, schema, system=False, stats=False):
    """Tables, views, materialized views, foreign tables and sequences of a schema (callers pick the kinds they need).
    With `stats`, each also carries what PostgreSQL's statistics say about it (size, dead rows, writes, scans, last vacuum and analyze)."""
    hide = "" if system else " AND " + NOT_IN_EXTENSION.format(oid="c.oid", catalog="pg_class")
    if stats:
        rows = conn.execute(
            f"""SELECT c.relname, c.relkind::text, CASE WHEN c.reltuples < 0 THEN NULL ELSE c.reltuples::bigint END,
                       CASE WHEN c.relkind IN ('r', 'm', 't') THEN pg_total_relation_size(c.oid) END,
                       CASE WHEN c.relkind IN ('r', 'm', 'p') THEN pg_indexes_size(c.oid) END,
                       s.n_live_tup, s.n_dead_tup, s.n_tup_ins + s.n_tup_upd + s.n_tup_del, s.seq_scan, s.idx_scan,
                       greatest(s.last_vacuum, s.last_autovacuum), greatest(s.last_analyze, s.last_autoanalyze)
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace LEFT JOIN pg_stat_all_tables s ON s.relid = c.oid
                WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S') AND NOT c.relispartition{hide}
                ORDER BY c.relname""", (schema,)).fetchall()
        found = []
        for name, kind, estimate, total, index_size, live, dead, writes, seq, idx, vacuum, analyze in rows:
            dead_percent = round(dead * 100 / (live + dead), 1) if dead is not None and (live or 0) + dead > 0 else None
            found.append({"name": name, "kind": KINDS[kind], "estimate": estimate, "size": total, "size_text": size_text(total) if total is not None else None,
                          "index_size_text": size_text(index_size) if index_size is not None else None, "dead": dead, "dead_percent": dead_percent,
                          "writes": writes, "seq_scans": seq, "index_scans": idx, "last_vacuum": vacuum, "last_analyze": analyze,
                          "has_stats": live is not None})
        return found
    rows = conn.execute(
        f"""SELECT c.relname, c.relkind::text, CASE WHEN c.reltuples < 0 THEN NULL ELSE c.reltuples::bigint END
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S') AND NOT c.relispartition{hide}
            ORDER BY c.relname""", (schema,)).fetchall()
    return [{"name": name, "kind": KINDS[kind], "estimate": estimate} for name, kind, estimate in rows]


def tables_summary(items, conn):
    """The totals above a Tables list: how many, their size, rows, dead rows, and since when the counters count."""
    tables = [t for t in items if t.get("has_stats")]
    reset = conn.execute("SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()").fetchone()
    return {"count": len(items), "size_text": size_text(sum(t["size"] or 0 for t in items)), "rows": sum(t["estimate"] or 0 for t in tables),
            "dead": sum(t["dead"] or 0 for t in tables), "writes": sum(t["writes"] or 0 for t in tables),
            "never_vacuumed": sum(1 for t in tables if t["last_vacuum"] is None and t["kind"] in ("table", "materialized view")),
            "never_analyzed": sum(1 for t in tables if t["last_analyze"] is None and t["kind"] in ("table", "materialized view")),
            "stats_reset": reset[0] if reset else None}


def view_ddl(conn, schema, name):
    """CREATE VIEW / CREATE MATERIALIZED VIEW (with its indexes) for a view or materialized view."""
    info = relation_info(conn, schema, name, kinds=("v", "m"))
    body = conn.execute("SELECT pg_get_viewdef(c.oid, true) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = %s AND c.relname = %s", (schema, name)).fetchone()[0].strip().rstrip(";")
    qualified = f"{_quote(conn, schema)}.{_quote(conn, name)}"
    if info["relkind"] == "v":
        return f"CREATE OR REPLACE VIEW {qualified} AS\n{body};"
    statements = [f"CREATE MATERIALIZED VIEW {qualified} AS\n{body}\nWITH {'DATA' if info['populated'] else 'NO DATA'};"]
    statements += [index["definition"] + ";" for index in table_indexes(conn, schema, name)]
    return "\n\n".join(statements)


TRIGGER_EVENTS = ((4, "INSERT"), (8, "DELETE"), (16, "UPDATE"), (32, "TRUNCATE"))
TRIGGER_STATES = {"O": "enabled", "D": "disabled", "R": "enabled (replica)", "A": "enabled (always)"}


def table_triggers(conn, schema, table):
    rows = conn.execute(
        """SELECT t.tgname, pg_get_triggerdef(t.oid), t.tgenabled::text, t.tgtype::int, p.proname
           FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN pg_proc p ON p.oid = t.tgfoid
           WHERE n.nspname = %s AND c.relname = %s AND NOT t.tgisinternal
           ORDER BY t.tgname""", (schema, table)).fetchall()
    result = []
    for name, definition, enabled, tgtype, function in rows:
        timing = "INSTEAD OF" if tgtype & 64 else ("BEFORE" if tgtype & 2 else "AFTER")
        result.append({"name": name, "definition": definition, "state": TRIGGER_STATES.get(enabled, enabled), "function": function,
                       "timing": timing, "events": " OR ".join(label for bit, label in TRIGGER_EVENTS if tgtype & bit),
                       "level": "ROW" if tgtype & 1 else "STATEMENT"})
    return result


def list_functions(conn, schema, procedures=False, system=False):
    """Functions (including aggregates and window functions) or, with procedures=True, procedures of a schema."""
    hide = "" if system else " AND " + NOT_IN_EXTENSION.format(oid="p.oid", catalog="pg_proc")
    kinds = "('p')" if procedures else "('f', 'a', 'w')"
    rows = conn.execute(
        f"""SELECT p.oid::bigint, p.proname, pg_get_function_identity_arguments(p.oid),
                   CASE WHEN p.prokind = 'p' THEN NULL ELSE pg_get_function_result(p.oid) END, l.lanname, p.prokind::text
            FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
            WHERE n.nspname = %s AND p.prokind IN {kinds}{hide}
            ORDER BY p.proname, 3""", (schema,)).fetchall()
    return [{"oid": oid, "name": name, "args": args, "signature": f"{name}({args})", "returns": returns or "",
             "language": language, "kind": {"f": "function", "a": "aggregate", "w": "window function", "p": "procedure"}[kind]}
            for oid, name, args, returns, language, kind in rows]


VOLATILITY = {"i": "immutable", "s": "stable", "v": "volatile"}
PARALLEL = {"s": "safe", "r": "restricted", "u": "unsafe"}


def function_info(conn, schema, oid):
    """Properties and source of one function or procedure, looked up by oid but only inside the named schema."""
    try:
        oid = int(oid)
    except (TypeError, ValueError):
        raise PgError("That function was not found in this schema.")
    row = conn.execute(
        """SELECT p.proname, pg_get_userbyid(p.proowner), l.lanname, p.prokind::text,
                  pg_get_function_arguments(p.oid), CASE WHEN p.prokind = 'p' THEN NULL ELSE pg_get_function_result(p.oid) END,
                  p.provolatile::text, p.prosecdef, p.proisstrict, p.proparallel::text, obj_description(p.oid, 'pg_proc'),
                  CASE WHEN p.prokind = 'a' THEN NULL ELSE pg_get_functiondef(p.oid) END
           FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
           WHERE n.nspname = %s AND p.oid = %s""", (schema, oid)).fetchone()
    if row is None:
        raise PgError("That function was not found in this schema.")
    name, owner, language, kind, args, returns, volatility, secdef, strict, parallel, comment, ddl = row
    return {"name": name, "owner": owner, "language": language, "arguments": args, "returns": returns or "",
            "kind": {"f": "function", "a": "aggregate", "w": "window function", "p": "procedure"}[kind],
            "volatility": VOLATILITY.get(volatility, volatility), "security": "definer" if secdef else "invoker",
            "strict": strict, "parallel": PARALLEL.get(parallel, parallel), "comment": comment or "",
            "ddl": ddl or f"-- {name} is an aggregate; PostgreSQL has no single definition to display."}


def sequence_info(conn, schema, name):
    relation_info(conn, schema, name, kinds=("S",))  # raises PgError when missing
    row = conn.execute(
        """SELECT sequenceowner, data_type::text, start_value, min_value, max_value, increment_by, cycle, cache_size, last_value
           FROM pg_sequences WHERE schemaname = %s AND sequencename = %s""", (schema, name)).fetchone()
    owner, data_type, start, minimum, maximum, increment, cycle, cache, last = row
    owned = conn.execute(
        """SELECT t.relname, a.attname
           FROM pg_class s JOIN pg_namespace n ON n.oid = s.relnamespace
           JOIN pg_depend d ON d.objid = s.oid AND d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass
                AND d.deptype IN ('a', 'i')
           JOIN pg_class t ON t.oid = d.refobjid JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid
           WHERE n.nspname = %s AND s.relname = %s""", (schema, name)).fetchone()
    return {"owner": owner, "type": data_type, "start": start, "min": minimum, "max": maximum, "increment": increment,
            "cycle": cycle, "cache": cache, "last": last, "owned_by": f"{owned[0]}.{owned[1]}" if owned else ""}


def sequence_ddl(conn, schema, name):
    info = sequence_info(conn, schema, name)
    qualified = f"{_quote(conn, schema)}.{_quote(conn, name)}"
    ddl = (f"CREATE SEQUENCE {qualified}\n    AS {info['type']}\n    INCREMENT BY {info['increment']}\n    MINVALUE {info['min']}"
           f"\n    MAXVALUE {info['max']}\n    START WITH {info['start']}\n    CACHE {info['cache']}\n    {'' if info['cycle'] else 'NO '}CYCLE")
    if info["owned_by"]:
        table, column = info["owned_by"].split(".", 1)
        ddl += f"\n    OWNED BY {_quote(conn, schema)}.{_quote(conn, table)}.{_quote(conn, column)}"
    return ddl + ";"


TYPE_KINDS = {"e": "enum", "d": "domain", "c": "composite", "r": "range"}


def list_types(conn, schema, system=False):
    """Enums, domains, standalone composite types and range types of a schema."""
    hide = "" if system else " AND " + NOT_IN_EXTENSION.format(oid="t.oid", catalog="pg_type")
    rows = conn.execute(
        f"""SELECT t.typname, t.typtype::text FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
            LEFT JOIN pg_class rel ON rel.oid = t.typrelid
            WHERE n.nspname = %s AND t.typtype IN ('e', 'd', 'c', 'r') AND (t.typtype <> 'c' OR rel.relkind = 'c'){hide}
            ORDER BY t.typname""", (schema,)).fetchall()
    return [{"name": name, "kind": TYPE_KINDS[kind]} for name, kind in rows]


def column_types(conn):
    """The types a column in this database can have besides the built-in ones: enums, domains, composite and range types, and the
    base types extensions add (citext, hstore, ...). [(name to type, what it is)], names schema-qualified when they are not on the search path."""
    rows = conn.execute(
        """SELECT format_type(t.oid, NULL),
                  CASE t.typtype WHEN 'e' THEN 'enum' WHEN 'd' THEN 'domain over ' || format_type(t.typbasetype, t.typtypmod) WHEN 'c' THEN 'composite type'
                                 WHEN 'r' THEN 'range type' ELSE 'type from extension ' || coalesce(e.extname, '?') END
           FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace LEFT JOIN pg_class rel ON rel.oid = t.typrelid
           LEFT JOIN pg_depend d ON d.classid = 'pg_type'::regclass AND d.objid = t.oid AND d.deptype = 'e'
           LEFT JOIN pg_extension e ON e.oid = d.refobjid
           WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') AND n.nspname !~ '^pg_temp'
             AND t.typcategory <> 'A'
             AND ((t.typtype IN ('e', 'd', 'r')) OR (t.typtype = 'c' AND rel.relkind = 'c') OR (t.typtype = 'b' AND e.oid IS NOT NULL))
           ORDER BY 1""").fetchall()
    return [(name, kind) for name, kind in rows]


def table_options(conn):
    """What New table can offer besides the columns: the table access methods of this server (heap, and any an extension adds) and the composite
    types a table can be made OF, with their fields."""
    methods = [r[0] for r in conn.execute("SELECT amname FROM pg_am WHERE amtype = 't' ORDER BY (amname = 'heap') DESC, amname").fetchall()]
    rows = conn.execute(
        """SELECT n.nspname, t.typname,
                  (SELECT json_agg(a.attname ORDER BY a.attnum) FROM pg_attribute a WHERE a.attrelid = t.typrelid AND a.attnum > 0 AND NOT a.attisdropped)
           FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace JOIN pg_class rel ON rel.oid = t.typrelid
           WHERE t.typtype = 'c' AND rel.relkind = 'c' AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') AND n.nspname !~ '^pg_temp'
           ORDER BY 1, 2""").fetchall()
    return methods, [{"schema": s, "name": n, "fields": fields or []} for s, n, fields in rows]


def database_tables(conn, with_views=False):
    """Every ordinary table of the database (user schemas) with its columns, for the foreign key picker.
    `with_views` adds views, materialized views and foreign tables, for the SQL runner's hints (each entry then says its kind)."""
    kinds = ["r", "p", "v", "m", "f"] if with_views else ["r", "p"]
    rows = conn.execute(
        """SELECT n.nspname, c.relname, c.relkind::text,
                  (SELECT json_agg(json_build_object('name', a.attname, 'type', format_type(a.atttypid, a.atttypmod)) ORDER BY a.attnum)
                   FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped)
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE c.relkind = ANY(%s) AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') AND n.nspname !~ '^pg_temp'
           ORDER BY 1, 2""", (kinds,)).fetchall()
    return [{"schema": s, "name": t, "kind": KINDS[k], "columns": columns or []} for s, t, k, columns in rows]


def type_info(conn, schema, name):
    row = conn.execute(
        """SELECT t.oid::bigint, t.typtype::text, pg_get_userbyid(t.typowner), t.typrelid::bigint,
                  CASE WHEN t.typtype = 'd' THEN format_type(t.typbasetype, t.typtypmod) END, t.typdefault, t.typnotnull,
                  obj_description(t.oid, 'pg_type')
           FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace LEFT JOIN pg_class rel ON rel.oid = t.typrelid
           WHERE n.nspname = %s AND t.typname = %s AND t.typtype IN ('e', 'd', 'c', 'r')
             AND (t.typtype <> 'c' OR rel.relkind = 'c')""", (schema, name)).fetchone()
    if row is None:
        raise PgError(f"Type {schema}.{name} was not found.")
    oid, kind, owner, relid, base, default, notnull, comment = row
    info = {"name": name, "kind": TYPE_KINDS[kind], "owner": owner, "comment": comment or "", "labels": [], "fields": [],
            "base": base or "", "default": default or "", "not_null": notnull, "constraints": [], "subtype": ""}
    if kind == "e":
        info["labels"] = [r[0] for r in conn.execute("SELECT enumlabel FROM pg_enum WHERE enumtypid = %s ORDER BY enumsortorder", (oid,))]
    elif kind == "c":
        info["fields"] = [{"name": n, "type": t} for n, t in conn.execute(
            """SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute
               WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped ORDER BY attnum""", (relid,))]
    elif kind == "d":
        info["constraints"] = [{"name": n, "definition": d} for n, d in conn.execute(
            # PostgreSQL 18 records NOT NULL as a constraint too; it is already shown as "Not null" / NOT NULL.
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE contypid = %s AND contype <> 'n' ORDER BY conname", (oid,))]
    elif kind == "r":
        info["subtype"] = conn.execute("SELECT format_type(rngsubtype, NULL) FROM pg_range WHERE rngtypid = %s", (oid,)).fetchone()[0]
    return info


def type_ddl(conn, schema, name):
    info = type_info(conn, schema, name)
    qualified = f"{_quote(conn, schema)}.{_quote(conn, name)}"
    if info["kind"] == "enum":
        labels = ", ".join("'" + label.replace("'", "''") + "'" for label in info["labels"])
        return f"CREATE TYPE {qualified} AS ENUM ({labels});"
    if info["kind"] == "composite":
        fields = ",\n".join(f"    {_quote(conn, f['name'])} {f['type']}" for f in info["fields"])
        return f"CREATE TYPE {qualified} AS (\n{fields}\n);"
    if info["kind"] == "range":
        return f"CREATE TYPE {qualified} AS RANGE (\n    SUBTYPE = {info['subtype']}\n);"
    ddl = f"CREATE DOMAIN {qualified} AS {info['base']}"
    if info["default"]:
        ddl += f"\n    DEFAULT {info['default']}"
    if info["not_null"]:
        ddl += "\n    NOT NULL"
    ddl += "".join(f"\n    CONSTRAINT {_quote(conn, c['name'])} {c['definition']}" for c in info["constraints"])
    return ddl + ";"


def table_columns(conn, schema, table):
    # pg_attribute covers views and materialized views too, unlike information_schema.columns.
    rows = conn.execute(
        """SELECT a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
                  pg_get_expr(d.adbin, d.adrelid), a.attidentity::text, a.attgenerated::text
           FROM pg_attribute a
           JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
           LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
           WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
           ORDER BY a.attnum""", (schema, table)).fetchall()
    # For a generated column `default` holds its expression; `identity` is "a" (ALWAYS) or "d" (BY DEFAULT).
    return [{"name": n, "type": t, "nullable": nullable, "default": default or "", "identity": identity, "generated": generated}
            for n, t, nullable, default, identity, generated in rows]


def display(value):
    """Text shown in a result cell."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        return "\\x" + data[:32].hex() + ("…" if len(data) > 32 else "")
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return str(value)


def fetch_rows(conn, schema, table, page, raw=False):
    """One page of rows. With raw=True each row also carries the exact text PostgreSQL has for every cell ("raw", None for NULL),
    which the editable grid sends back to prove a cell is still what the person saw."""
    columns = table_columns(conn, schema, table)
    if not columns:
        raise PgError(f"{schema}.{table} does not exist or has no columns.")
    page = max(int(page or 1), 1)
    extra = sql.SQL(", ").join(sql.SQL("t.{}::text").format(sql.Identifier(c["name"])) for c in columns) if raw else None
    query = sql.SQL("SELECT t.*{} FROM {}.{} t LIMIT %s OFFSET %s").format(
        sql.SQL(", ") + extra if raw else sql.SQL(""), sql.Identifier(schema), sql.Identifier(table))
    rows = conn.execute(query, (PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()[:PAGE_SIZE + 1]
    width = len(columns)
    result = {
        "columns": columns, "page": page,
        "rows": [[display(value) for value in row[:width]] for row in rows[:PAGE_SIZE]],
        "has_next": len(rows) > PAGE_SIZE,
    }
    if raw:
        result["raw"] = [list(row[width:]) for row in rows[:PAGE_SIZE]]
    return result


MAINTENANCE = {"vacuum": ("VACUUM {}", "Vacuum"), "analyze": ("ANALYZE {}", "Analyze"), "vacuum_analyze": ("VACUUM (ANALYZE) {}", "Vacuum and analyze"),
               "reindex": ("REINDEX TABLE {}", "Reindex")}


def run_maintenance(server, database, schema, table, operation):
    """VACUUM / ANALYZE / REINDEX of one table. These cannot run inside a transaction block, so this connection is in autocommit mode; the
    statement is built from the fixed list above and the table name is quoted as an identifier."""
    if operation not in MAINTENANCE:
        raise PgError("That maintenance operation is not available.")
    template, label = MAINTENANCE[operation]
    try:
        conn = _open(server, database)
    except psycopg.Error as error:
        raise PgError(_message(error))
    except ValueError as error:
        raise PgError(str(error))
    try:
        conn.autocommit = True
        conn.execute("SET statement_timeout = '600s'")            # maintenance may take much longer than a query
        conn.execute(sql.SQL(template).format(sql.Identifier(schema, table)))
    except psycopg.Error as error:
        raise PgError(_message(error))
    finally:
        conn.close()
    return f"{label} finished on {schema}.{table}."


def run_sql(server, statement, database=None):
    """Run user SQL in a read-only transaction with a timeout and a row cap."""
    started = time.monotonic()
    with connect(server, database) as conn:
        cursor = conn.execute(statement)
        elapsed = int((time.monotonic() - started) * 1000)
        if cursor.description is None:
            return {"columns": [], "rows": [], "truncated": False, "count": 0,
                    "message": cursor.statusmessage or "OK", "ms": elapsed}
        limit = int(settings.MAX_ROWS)
        rows = cursor.fetchmany(limit + 1)
        return {
            "columns": [column.name for column in cursor.description],
            "rows": [[display(value) for value in row] for row in rows[:limit]],
            "truncated": len(rows) > limit, "count": min(len(rows), limit), "message": "", "ms": elapsed,
        }
