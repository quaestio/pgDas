# Changelog

All notable changes to PGDAS are listed here, newest first. How to upgrade is in [UPGRADING.md](UPGRADING.md).

The format is based on [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html). Dates are ISO 8601 (YYYY-MM-DD).

## [Unreleased]

**Upgrading from 1.2.0:** run `python manage.py migrate` (two new columns on backups).

### Added
- **Export popup**: choose one or several tables, CSV, JSON or SQL, and the options (separator, NULL text, header row, structure and/or
  data, ZIP or gzip), then save a file or view it as text. Several CSV or JSON tables arrive as one ZIP.
- **Import a `.sql` file** from a Tables list (Super Users): check it first, then import it, all or nothing. The list also
  has a **SQL runner** button.
- **A second copy of backups** in another folder or on another server over SFTP (`PGDAS_BACKUP_COPY_TO`).
- **Run script** in the SQL runner (Super Users): several statements, checked first, then all or nothing.
- **Backups as `.sql`**: choose `.dump` or `.sql` when backing up or scheduling. A `.sql` backup is restored as a whole, without owners.

## [1.2.0] - 2026-12-17

**Upgrading from 1.1.0:** no database changes; update the files and restart. See [UPGRADING.md](UPGRADING.md).

### Added
- **Search** (the Search button on a server): find a table, view, column, function, procedure, sequence, index or schema by part of its name,
  in every database you may read or in one. Only names are read, never data; each match opens in the Object Browser.

- **Import from JSON, JSON Lines and Excel (.xlsx)** as well as CSV. JSON keys become the column names; an Excel sheet is chosen in the
  dialog and its dates arrive as ISO 8601 text. The same mapping, preview and review as before: nothing is saved until you confirm, and
  the whole import can be undone from the audit log. Excel files are read by PGDAS with the Python standard library only (no macros or
  formulas are run; the file is checked for size first).

- **Restore options:** restore into a new database **or an existing empty one** (anything else is refused, so nothing is overwritten),
  only some schemas, structure only (no rows), and with owners and privileges kept. **Contents** on each backup lists its schemas and
  tables and whether their rows are in the file. Single tables are chosen when the backup is made ("only these tables"), because a
  finished backup cannot give a table back with its keys and indexes.

### Fixed
- The Windows installer wrote `.env` with a byte-order mark; it is now plain UTF-8.
- Docker Compose now passes the settings in `.env` (email, alerts, `PGDAS_PUBLIC_URL`, limits) into the container. Before, only a few were passed.
- Object Browser links that name a tab (Search results for a column) now open that tab; the restore form is readable in the Backups table.

## [1.1.0] - 2026-12-01

**Upgrading from 1.0.0:** run `python manage.py migrate`. On a **shared** installation, alerts also need new recipients. Both are
explained in [UPGRADING.md](UPGRADING.md).

### Security
- **Data grid permissions.** In 1.0.0 an employee who had any one of *insert*, *update* or *delete* on a database could do all
  three in the data grid. Adding, changing and removing rows now each need their own permission. This affects people whose
  **Custom** access ticks only some of the three; the Viewer level could not change rows.

### Added
- **Schemas, views, materialized views and sequences** can be created, renamed and dropped from the Object Browser (Super Users),
  each through the review popup.
- **New table:** table access method, `OF` type, TOAST storage parameters, exclude constraints (also under Add constraint) and a
  comment on each constraint. Constraints and indexes can be added to partitioned tables.
- **SQL runner:** saved statements (named, personal, kept per server); hints that understand table aliases.
- **Audit log:** attaching or detaching a partition can be undone.
- **Table & index health:** ranked findings with the SQL that fixes each, Run it now for `VACUUM` and `ANALYZE`, and an exact
  measure with `pgstattuple`.
- **Alerts per organization:** each organization has its own email recipients, who confirm their address and can stop at any time,
  and its own webhook, with an hourly limit. New optional settings: `PGDAS_PUBLIC_URL`, `PGDAS_ALERT_MAX_PER_HOUR`,
  `PGDAS_ALERT_MAX_RECIPIENTS`.
- **Alert limits per server:** a Super User can set when each alert starts, server by server.
- **Setup check** page and `python manage.py readiness`: what is set up, what is missing and how to fix it.
- A Windows installer script (`scripts/install-windows.ps1`), `UPGRADING.md`, `SECURITY.md`, screenshots in the README, a
  GitHub Actions workflow that runs the tests, and a Donate link in the footer.

### Changed
- **Alerts on shared installations:** the installation's own `PGDAS_ALERT_EMAIL_TO` and `PGDAS_ALERT_WEBHOOK_URL` no longer
  receive the alerts of organizations' servers. An organization gets alerts only after it sets its own recipients or webhook.
  Dedicated installations (the default) keep using these settings until the organization sets its own.
- **Dashboards and table & index health** are now also open to employees, only for the databases they have access to.
- A change refused by PostgreSQL's own privileges now says that PostgreSQL blocked it and names the saved login.
- The README is rewritten around how access works.

### Fixed
- The SQL runner's tables-and-columns panel disappeared when the sidebar was collapsed.
- Session ages (oldest transaction, longest query) could show a few milliseconds below zero.
- A materialized view created `WITH NO DATA` no longer breaks the preview of its own creation or drop.
- A sender name with a dot in `PGDAS_ALERT_EMAIL_FROM`, such as `pgdas.org <no-reply@pgdas.org>`, is now accepted.
## [1.0.0] - 2026-11-16

The first release of PGDAS, the PostgreSQL Database Access System: a web admin for PostgreSQL built with Django.

### Added
- **Browse:** one Object Browser tree from servers down to columns and types, with Properties and a **Create statement** tab for
  every object; tables with statistics, **Details**, **Import** (CSV) and **Export** (CSV, JSON, SQL); a server overview;
  partitioned tables, with create, attach and detach.
- **SQL runner:** read queries in a `READ ONLY` transaction with a timeout and a row cap; paged results with export; database
  list, tables-and-columns panel, hints, coloured keywords, query builder and statement history.
- **Reviewed changes:** `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, `DROP`, `CREATE`, `ALTER`, `GRANT` and `REVOKE`, each checked in
  a transaction that is rolled back, confirmed, and written to the audit log before it is committed; undo for updates and
  re-insert for deletes; table, column, index and constraint editing; inline row editing.
- **Operate:** dashboards with explained server settings, live sessions, alerts and size trends, and backups with schedules and
  restore into a new database.
- **Accounts and access:** organizations, access levels per database, email sign-in and verification, encrypted server passwords,
  encrypted server numbers in links (`PGDAS_STRICT_SERVER_IDS=1` refuses old plain numbers), and a version number in the footer.

### Security
- Changing `PGDAS_SECRET_KEY` (or `PGDAS_ENCRYPTION_KEY`) makes saved passwords unreadable and old server links stop working.

[Unreleased]: https://github.com/quaestio/pgDas/compare/v1.2.0...HEAD
[1.2.0]: https://github.com/quaestio/pgDas/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/quaestio/pgDas/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/quaestio/pgDas/releases/tag/v1.0.0
