<p align="center"><img src="static/img/pgdas-400.png" alt="PGDAS — PostgreSQL Database Access System" width="300"></p>

# PGDAS — PostgreSQL Database Access System

A web admin for PostgreSQL where **you decide what each person may do on each database**. Browse and query your servers, review
every change before it runs, keep an audit log, take backups and watch the health of your databases. Built with Django; nothing is
installed on the PostgreSQL servers you manage.

**Version 1.2.0** ([changelog](CHANGELOG.md) · [upgrading](UPGRADING.md) · [security](SECURITY.md)).

![The Object Browser: a database's tables with their statistics](docs/screenshots/tables.jpg)

| | |
|---|---|
| ![SQL runner with the tables panel, coloured keywords and paged results](docs/screenshots/sql-runner.jpg) | ![Server overview with connections, work done and key settings](docs/screenshots/server-overview.jpg) |
| ![Dashboards with charts and the settings that explain them](docs/screenshots/dashboards.jpg) | ![The review popup every change goes through](docs/screenshots/review-popup.jpg) |

## Contents
[How access works](#how-access-works) · [Features](#features) · [Install](#install) · [First steps](#first-steps) ·
[Scheduled jobs](#scheduled-jobs) · [Changing data](#changing-data) · [Backups](#backups) · [Monitoring and alerts](#monitoring-and-alerts) ·
[PGDAS's own database](#pgdass-own-database) · [Security](#security) · [Upgrading](#upgrading) · [Tests](#tests)

## How access works

1. A **Super User** adds a PostgreSQL server and the login PGDAS connects with. Nobody else can add or change a server.
2. The Super User adds **employees** and gives each one a level **per database**. Databases without a level are hidden from them.
3. **PGDAS is the first gate.** The employee can do only what you gave them, even when the saved login is a PostgreSQL superuser.
4. **PostgreSQL is the second gate.** PGDAS can never do more than the saved login may do. A server saved with a read-only login
   stays read-only for everyone.

Employees need no PostgreSQL account of their own.

| Level | May do |
|---|---|
| **Viewer** | Browse and export. Cannot add, change or delete a database, table, column or row. |
| **Editor** | Viewer, plus add, change and delete rows. |
| **Designer** | Editor, plus create, alter, drop and empty tables, and views, sequences and schemas. |
| **Custom** | Any other combination, ticked one by one under **Advanced**. |

Extra ticks, off unless you set them: **Run SQL** (type their own read queries) and **Maintenance** (`VACUUM`, `ANALYZE`,
`REINDEX`). Export and backups can be set per person under Advanced.

**Only a Super User** can add servers, create or drop databases and roles, grant or revoke privileges, restore backups, change
server settings, see server-wide monitoring and manage employees.

**Functions, triggers and extensions** are the one exception to "your tick is enough": for an employee they also need a restricted
PostgreSQL login on that assignment, because PGDAS cannot check what such code would do with the saved login's power.

Two limits to know: a trigger already in your database runs with the connected login's power when an employee changes a row; and
PGDAS permissions apply inside PGDAS only, not to someone who connects with their own PostgreSQL password. The full rules are in
the [accounts and permissions guide](docs/permissions.md).

## Features

**Browse**
- One Object Browser tree: servers, databases, roles, tablespaces, catalogs, extensions, event triggers, publications, schemas,
  tables, views, materialized views, functions, procedures, sequences, types and domains. Every object has Properties and its
  `CREATE` SQL (never with a password).
- Tables with statistics (rows, size, dead rows, scans, last vacuum and analyze) and **Import** (CSV, JSON, JSON Lines, Excel) / **Export** (one or several tables as CSV, JSON or SQL).
- **Search** a server for a table, column or function by part of its name, across the databases you may read.

**Query and change**
- SQL runner: read queries run in a `READ ONLY` transaction with a timeout and a row cap; coloured keywords, hints, a query
  builder, saved statements, history and paged results with export.
- Editable data grid, and reviewed dialogs for tables, columns, indexes, constraints, partitions, views, sequences and schemas.
- Every change is previewed, confirmed and written to the audit log, with **Undo** for updates and **Re-insert** for deletes.

**Servers**
- Passwords and keys are encrypted and never sent back to the browser.
- Direct, **SSH tunnel** (password or key) or **Kerberos**; SSL modes; paste a connection string.
- "Save password" can be switched off: a Super User then unlocks the server for a limited time.
- Plain-language help when a server refuses the connection (including the `pg_hba.conf` line to add).

**Operate**
- Backups with schedules and restore into a new database.
- Live sessions, blocked and slow queries.
- Dashboards, table and index health, alerts by email or webhook, size trends.
- **Setup check**: what is set up, what is missing and how to fix it.

**Accounts**
- Email sign-in, invitations, email verification, sign-in lockout, optional IP address list.
- **Dedicated** (one organization, the default) or **shared** (many separate organizations, with optional public registration).

## Install

Requires Python 3.12 or newer and, for a shared installation, a PostgreSQL database of its own for PGDAS
([below](#pgdass-own-database)). For a quick try, SQLite needs nothing.

### Without Docker (Windows, macOS, Linux)

```bash
python -m venv .venv
.venv/Scripts/activate       # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env         # PGDAS_DEBUG=1 for local use, or PGDAS_SECRET_KEY for a server
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py installation_token     # prints the one-time setup token
waitress-serve --listen=127.0.0.1:8000 pgdas.wsgi:application
```

Open http://127.0.0.1:8000/setup/, enter the token and create your organization with its first Super User. The email address is
the sign-in ID. Use the virtual environment's Python, not the system one.

**Windows installer:** `powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1` does these steps (add `-Sqlite` to try
it with one file, `-DryRun` to see what it would do). With `-Tasks`, in an elevated PowerShell, it also registers scheduled tasks
for the server, `run_watch` and `run_backups`. It has been run for real with `-Sqlite` (twice, on a clean copy); the scheduled-task step has been checked with `-DryRun` only, so read it before using `-Tasks` on a server.

### With Docker

```bash
cp .env.example .env        # set PGDAS_SECRET_KEY and PGDAS_APP_DB_PASSWORD
docker compose --profile postgres up -d --build
docker compose exec pgdas python manage.py installation_token
```

To try it with one SQLite file and no database container: `PGDAS_APP_DB_ENGINE=sqlite docker compose up -d --build`. PGDAS listens
on http://localhost:8000 only. The [scheduled jobs](#scheduled-jobs) are not started by Compose.

### Putting it on a server

Put an https reverse proxy (nginx, Caddy) in front, and set in `.env`: `PGDAS_ALLOWED_HOSTS`, `PGDAS_CSRF_TRUSTED_ORIGINS`,
`PGDAS_PUBLIC_URL`, and `PGDAS_BEHIND_HTTPS_PROXY=1` when the proxy ends HTTPS. Email (`PGDAS_EMAIL_HOST` and related) is needed for
invitations, verification, registration and alerts. Every setting is explained in [`.env.example`](.env.example).

## First steps

1. **Add server:** name, host, port, user name, password and SSL mode; test it, then save. Adding a server changes nothing on it.
   Choose the login with care: it is the most anyone can do through PGDAS. A read-only role (for example one granted
   `pg_read_all_data`) keeps that server read-only. Use `sslmode=require` or stronger for remote servers.
2. **Employees > + Add Employee**, then **Access** on their row to give a level per database.
3. **Employees > Setup check** to see what is still missing.
4. Set up the two scheduled jobs below.

## Scheduled jobs

Sampling, alerts and scheduled backups happen only when these run (cron on Linux, Task Scheduler on Windows):

```cron
* * * * *    cd /path/to/pgdas && .venv/bin/python manage.py run_watch
*/10 * * * * cd /path/to/pgdas && .venv/bin/python manage.py run_backups
```

`run_watch` samples only the servers that are due, so running it every minute is correct. Run both as the same user as the web
application.

Other commands, run on the server host:

| Command | Does |
|---|---|
| `readiness` | What is set up and what is missing (`--problems` for only what needs attention) |
| `sync_access` | Gives people with server-wide access the databases created since the last run |
| `organizations` | Lists organizations; switches one, or its monitoring, off or on |
| `create_superuser` | Adds a Super User to an organization that has none |
| `unlock_signin` | Lifts a sign-in lockout |
| `verify_email`, `accounts_without_email` | Fix accounts that cannot sign in |

## Changing data

Super Users, and employees whose level allows it, can change things. Each change is checked first in a transaction that is rolled
back, run for real only if what you were shown is still true, and recorded in the audit log **before** it is committed.

| Statement | How it asks |
|---|---|
| `INSERT` | Runs at once. |
| `UPDATE` | The number of rows (and a warning without `WHERE`), then a button. |
| `DELETE` | The number of rows; you type **`ZAP`**. |
| `TRUNCATE`, `DROP` | A warning; you type **`TRUNCATE`** or **`DROP`**. |
| `CREATE`, `ALTER` | A list of what changes; a risky `ALTER` asks you to type **`ALTER`**. |
| Databases, roles, `GRANT`, `REVOKE` (Super Users) | A list of what changes. Dropping a database asks for **its name**; dropping a role asks for **`DROP`**. |

- **Undo an update:** old and new values are saved. Undo is all or nothing, only if the rows were not changed since, and needs a
  primary key and at most `PGDAS_MAX_UNDO_ROWS` rows (10,000). Side effects of triggers are not undone.
- **Re-insert deleted rows:** deleted rows are saved as JSON. At most `PGDAS_MAX_DELETE_ROWS` (10,000) rows per delete. Rows removed
  by `ON DELETE CASCADE` or a trigger are shown in the popup but **not** saved.
- **TRUNCATE** does not save rows; the audit log keeps the tables and counts.
- `CREATE DATABASE` and `DROP DATABASE` cannot run in a transaction, so they cannot be rolled back.
- One plain statement at a time. Passwords are never kept: the popup, audit log and history show `PASSWORD '********'`.

## Backups

**Backups** makes a `pg_dump` file (`.dump` or plain `.sql`) now or on a schedule (every N hours, keep the newest M). A restore goes into a
**new** database or an **empty** one, so nothing is overwritten; you can restore only some schemas or only the structure, and owners and
privileges are kept only if you ask. **Contents** shows what a backup holds. You can limit a backup to some schemas or
tables, leave out the data of big tables, and choose the compression level. Super Users restore, delete and schedule; employees may
create or download only if you allow it. Set `PGDAS_PG_BIN` if `pg_dump` is not on `PATH` and `PGDAS_BACKUP_DIR` for the files
(default `data/backups`).

Set `PGDAS_BACKUP_COPY_TO` to keep a second copy elsewhere: a folder that already exists, or `sftp://user@host/folder` with a key in
`PGDAS_BACKUP_COPY_KEY` (connect once with `ssh` first, so the server is in `known_hosts`). A failed copy is shown on the Backups page
and tried again by `run_backups`. Deleting a backup, by hand or by the schedule's limit, deletes its copy too.

## Monitoring and alerts

| Page | Shows | Who |
|---|---|---|
| **Monitor** | Sessions now, who blocks whom, slow and costly queries; cancel a query or end a session | Super Users |
| **Dashboards** | Charts over time: workload, connections and locks, cache, storage, WAL, replication, transaction ID age, with the settings that explain them | Super Users (whole server); employees (their own databases) |
| **Table & index health** | Tables that need vacuum, unused, duplicate or broken indexes, with the SQL that fixes each | Super Users; employees (their own databases; running a fix needs Maintenance) |
| **Alerts & trends** | What needs attention now, and database sizes over time | Super Users |

- Works with PostgreSQL 12 to 18 by design; it has been run against PostgreSQL 18.
- No agent: everything comes from PostgreSQL's own statistics. The machine's CPU, memory and disk are not shown, because
  PostgreSQL cannot report them. `pg_stat_statements` adds statement figures.
- **Alerts** (blocked sessions, long transactions and queries, connections near the limit, fast growth, unreachable server, failed or
  overdue backups) are sent when they start and end. Each organization sets its own email recipients, who confirm their address,
  and its webhook (Slack, Teams, Discord or any JSON POST).
- **Alert limits per server** change when each alert starts; empty fields use the `PGDAS_WATCH_*` settings.
- A Super User can change a server setting from the Dashboards page (reviewed, audited, `ALTER SYSTEM` and reload).

## PGDAS's own database

PGDAS keeps users, saved servers, the audit log and sessions in its own database, separate from the servers you manage.
`PGDAS_APP_DB_ENGINE` chooses it:

| Engine | Use it for | Needs |
|---|---|---|
| `postgresql` (default) | several people at once | a database and login |
| `sqlite` | trying PGDAS out, or one person | nothing: one file, `data/pgdas.sqlite3` (`PGDAS_SQLITE_PATH`) |

```sql
CREATE ROLE pgdas_app LOGIN PASSWORD '...';        -- add CREATEDB only if you will run the tests
CREATE DATABASE pgdas_identity OWNER pgdas_app;
```

Then set `PGDAS_APP_DB_NAME`, `_USER`, `_PASSWORD`, `_HOST`, `_PORT` and `_SSLMODE` in `.env` (`verify-full` when it is on another
machine). **Back it up** with `pg_dump`, or for SQLite copy the file while PGDAS is stopped. Moving between engines is described in
the [guide](docs/permissions.md).

## Security

- Do not expose PGDAS to the internet without https; consider a VPN or IP allow-list.
- `PGDAS_SECRET_KEY` signs sessions and, unless `PGDAS_ENCRYPTION_KEY` is set, encrypts saved passwords. Changing it makes them
  unreadable.
- PGDAS's database holds password hashes and encrypted server passwords: give its login to nobody else, keep `.env` out of git, and
  protect its backups.
- Employee SQL is read with PostgreSQL's own parser (not by searching for words), limited to one statement and approved functions.
- On a shared installation, saved servers and webhooks must be on the public internet unless you list exceptions.
- With a superuser saved on a server, PGDAS is the only thing limiting employees there. Where that matters, save a smaller login.

## Upgrading

Back up PGDAS's database and `.env`, then:

```bash
git fetch --tags
git checkout v1.2.0
pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
```

Then restart PGDAS. [UPGRADING.md](UPGRADING.md) has what to check for each version and how to go back, and the
[changelog](CHANGELOG.md) what changed. Security problems: see [SECURITY.md](SECURITY.md).

## Tests

The tests use the chosen engine and also a real PostgreSQL server, where they create and drop a scratch database
`pgdas_test_target`. Both logins need to be able to create databases.

```bash
# in .env, or as environment variables
PGDAS_TEST_PG_HOST=localhost
PGDAS_TEST_PG_PORT=5432
PGDAS_TEST_PG_USER=postgres
PGDAS_TEST_PG_PASSWORD=...
python manage.py test
```

Without a reachable PostgreSQL those tests are skipped and say why. They also run on every push through GitHub Actions
(`.github/workflows/tests.yml`).

## License

MIT — see [LICENSE](LICENSE).
