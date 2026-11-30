# PGDAS accounts and access control

PGDAS uses a custom accounts.User model. Existing user IDs, password hashes, sessions and foreign keys are preserved through the legacy auth_user table name. This is not Django's default user model. Django admin is not installed or routed.

## Installation

1. Install requirements and configure the application database.
2. Run `python manage.py migrate`.
3. Run `python manage.py installation_token` on the host.
4. Open `/setup/`, enter the token, organization, name, designation, email and password.
5. Setup permanently closes after the initial Super User is created. Token issuance then refuses further requests. Use `python manage.py changepassword <email>` for host-side recovery.

For this existing installation, an additive migration assigned existing users and servers to My organization. Existing PostgreSQL connections and passwords were retained. Rename the organization under Employees > Organization settings. Existing Django superusers became PGDAS Super Users; legacy staff became Editors, and other users became Viewers. No database grants were inferred for employees.

## Employees

Super Users can add and edit employees in their organization. **Email is the only sign-in ID**: there is no username. An address is unique across the whole installation (capital letters do not count), so no two people, in any organization, share one. Name is the display name. Edit Employee does not expose password fields and ignores submitted password changes. Existing users use Change Password in the header. Email changes do not change passwords. At least one active Super User must remain per organization.

An account that has no email address cannot sign in. `python manage.py accounts_without_email` lists them; a Super User gives each one an address under Employees > Edit. The migration that introduced this rule lower-cases every address, copies an address that was used as a username into the email field, and **stops and lists the accounts** if two of them would share an address; fix those and migrate again.

## Organizations

The first organization is created at `/setup/` together with its first Super User. Every organization always has at least one active Super User: the last one cannot be demoted, deactivated or deleted, and a new organization is created in one step with its first Super User. If an organization somehow has none, `python manage.py check` warns, and `python manage.py create_superuser --organization "<name>"` (run on the server host) adds one.

### Dedicated and shared installations

`PGDAS_MODE` in `.env` (nothing in the app can change it; restart to apply) decides how many organizations the installation serves:

- **dedicated** (default): exactly one organization, created at `/setup/`. Its people are added under Employees. There is no registering or creating of other organizations (those pages answer 404 or 403), and the "Restrict organization creation" switch is not shown. If an installation set to dedicated nevertheless holds several organizations (the mode was changed later), `manage.py check` warns and the Organization settings page shows a warning; they keep working, only creating more is switched off.
- **shared**: many organizations, each with its own people, servers, backups and audit log, completely separate; a person belongs to one organization and signs in with an email address that is unique across all of them. The signed-in person's organization name is shown in the header. New organizations come from the Create organization form of a Super User whose organization allows it (below) and, when switched on, from the public page `/register/`.

Public registration (shared only; `PGDAS_ALLOW_ORGANIZATION_REGISTRATION=1`, off by default): a visitor enters an organization name and their own details and becomes the first Super User of the new organization. A "Register your organization" link then appears on the sign-in page. It is protected by a limit of `PGDAS_REGISTRATIONS_PER_HOUR` attempts per address (counted in the server's memory, so per process), a hidden field that catches scripts, the usual password rules, and an optional cap `PGDAS_MAX_ORGANIZATIONS` on the number of organizations (unconfirmed registrations count). When the installation can send email (`PGDAS_EMAIL_HOST`), the organization and its Super User are created switched off and a link emailed to the address, valid for `PGDAS_REGISTRATION_CONFIRM_HOURS` hours, switches them on; without email they are active at once, so switch registration on only when that is acceptable. Registration is part of the sign-in page (a second tab, `Register your organization`), with a box of cautions (first Super User's responsibility, everything is recorded, changes to connected databases are real, least-privilege logins, email is the sign-in ID, strong password) and a required **Terms and Conditions** acceptance. The built-in terms are at `/terms/` (readable without signing in; a starting point, not legal advice); an operator with terms of their own sets `PGDAS_TERMS_URL` and the page links those instead. What was accepted (version, address, time) is stored in the audit record of the registration; change `VERSION` in `accounts/terms.py` when the built-in text changes. The sign-in page also carries a short notice that use is authorised-only and recorded. A visitor who tries an address that is already in use is told so, which reveals that the address exists; the attempt limit keeps that from being scraped.

`python manage.py organizations` (run on the server host: nobody inside PGDAS sees across organizations) lists the organizations with their numbers of people, Super Users and servers, `--disable "<name>"` / `--enable "<name>"` switches one off or on (its people can no longer use PGDAS), and `--purge-pending <hours>` removes registrations whose email link was never opened.

### Organization settings
Organizations are fully separate: a Super User sees nothing of another organization, including one they created. Under Employees > Organization settings a Super User sets:

- **Restrict organization creation** (shared installations only; on by default, also for every new organization). On: this organization's Super Users cannot create organizations. Off: they can, with **Create another organization** (organization name plus its first Super User, saved together). One installation can therefore have organizations that may create others and organizations that may not.
- **Allowed IP addresses** (optional): one address or range per line (`203.0.113.7`, `10.0.0.0/24`, IPv4 or IPv6, `#` for comments). Empty means no restriction. When set, **everyone except Super Users** can use PGDAS only from those addresses. It is checked on every request after sign-in: someone outside the list is signed out at once, sees "Access from this address is not allowed", and the refusal is recorded in the audit log with the address. **Super Users can always sign in from any address**, so a wrong list cannot lock everybody out.

Behind a reverse proxy PGDAS sees the proxy's address. List the proxies in `PGDAS_TRUSTED_PROXIES` (comma separated addresses or ranges) and the `X-Forwarded-For` header is then believed, but only from them, and the visitor is the first address from the right that is not itself a trusted proxy, so a forged header does not help. Without that setting the header is ignored.

## Assignments

Employees > Database permissions lists the exact server/database assignments and separate read, insert, update, delete, truncate, create, alter, drop, export, backup-create and backup-download grants. Viewers may only receive read/export. Editors default to read/insert/update on assignment; additional actions are explicit. Restore, schedules, role management, settings, monitoring and session control are restricted to Super Users. A new database is unassigned by default. Revoking read revokes all operations on that assignment.

An employee needs no PostgreSQL account of their own: PGDAS checks their permission and connects with the login saved on the server (see *Access by database, and the two gates* below). An assignment may optionally have its own restricted PostgreSQL login, stored encrypted; that login must not have superuser, createdb, createrole, replication or bypass-RLS attributes, directly or through inherited memberships. PostgreSQL still checks privileges: a PGDAS permission cannot grant what PostgreSQL refuses.

Use roles with only needed object privileges and only intended CONNECT privileges. Database owners must review functions, triggers, rules, operators and SECURITY DEFINER views/functions accessible to employee execution roles. PGDAS is not a sandbox for malicious database code or extensions. Server-wide PostgreSQL catalogs can expose names outside the assigned database through database-owned code; do not grant access to such code.

## Enforcement

Request-scoped checks filter Object Browser, SQL, backups and audit history. Organization scopes constrain saved server management and dashboard/monitoring data. Direct URLs and posted database IDs are checked. Employee history is limited to their own records with a currently assigned database. Legacy unscoped history stays available to organization Super Users.

SQL uses a PostgreSQL parser and exactly one statement per request. Employee SQL accepts supported reads and explicitly granted ordinary data/structure operations. Transaction control, role changes, cross-database facilities, arbitrary functions, unsupported casts and complex privileged ALTER operations are refused. Read-only transactions, and a restricted PostgreSQL login where one is set, provide additional checks. Unsupported employee SQL may require a Super User. Trigger row-change side effects also require corresponding action grants before commit. Confirmations never grant permission.

Export CSV requires export rights, is row-capped, and escapes spreadsheet formula prefixes. PostgreSQL read privileges alone do not enable the export endpoint. Users who can read data can of course copy what they can see.

## Application database (PostgreSQL or SQLite)

PGDAS keeps its users, saved servers, audit log and sessions in a database of its own, separate from the servers it manages. `PGDAS_APP_DB_ENGINE` chooses it: `postgresql` (default, recommended for any shared installation) or `sqlite` (one file, `PGDAS_SQLITE_PATH`; for trying PGDAS out or one person, because SQLite allows one writer at a time). One installation uses one engine; every migration is tested on both. For PostgreSQL, create the database and its login once, then configure:

```
PGDAS_APP_DB_NAME=pgdas_identity
PGDAS_APP_DB_USER=pgdas_app
PGDAS_APP_DB_PASSWORD=<set securely>
PGDAS_APP_DB_HOST=localhost
PGDAS_APP_DB_PORT=5432
PGDAS_APP_DB_SSLMODE=prefer
```

Provision this database separately from managed databases, then run `python manage.py migrate`. For remote connections use verified TLS (`verify-full`). The login needs `CREATEDB` only to run the automated tests.

To move to another PostgreSQL server, stop web/background writers, back up the database, export with `python manage.py dumpdata --natural-foreign --exclude contenttypes --exclude auth.permission --exclude sessions --indent 2 --output data/application-transfer.json`, configure the destination, run migrate, then loaddata. The migration creates Installation(pk=1); loaddata updates it. Preserve PGDAS_SECRET_KEY / PGDAS_ENCRYPTION_KEY and separately copy backup files. Protect the transfer file: it contains password hashes and encrypted connection credentials. Validate row counts, login, assignments and a test connection before restarting writers. Existing sessions require signing in again because sessions are not transferred.
## Upgrade another existing installation

Back up first. The custom user model intentionally keeps the legacy physical table and IDs. Before switching an old installation to the new model, set PGDAS_LEGACY_UPGRADE=1, run `python manage.py migrate accounts 0001 --fake-initial --skip-checks`, remove PGDAS_LEGACY_UPGRADE, then run `python manage.py migrate`. Do not leave transitional mode enabled while serving requests. Fresh installations do not use transitional mode. The local installation was already upgraded.

## Validation

Automated tests cover setup tokens/locking, employee creation/editing, password preservation, email login, last-administrator protection, cross-organization denial, assignment revocation, SQL transaction escapes, direct endpoint denial and audit atomicity. PostgreSQL integration checks use disposable scratch databases/roles. Desktop/mobile UI checks run against a copy of the application database, preserving live user data.

## Shared-installation hardening

- **Server addresses.** On a shared installation a saved server must be on the public internet (`PGDAS_SERVER_NETWORKS=public`, the default there); loopback, private, link-local and cloud-metadata addresses are refused when saving and at every connection, and the connection goes to the address that was checked. Exceptions go in `PGDAS_ALLOWED_SERVER_HOSTS`. Dedicated installations default to `any`.
- **Sign-in lockout.** 5 failed sign-ins for one email (existing or not) or 20 from one address lock it for 15 minutes, even with the right password; each lock is audited (`access.signin_locked`). Clear with `python manage.py unlock_signin [email] [--all]`.
- **Registration needs email.** Registering creates a waiting organization and person with no password; the person chooses a password from the emailed link, which switches both on. Unconfirmed registrations are removed after `PGDAS_REGISTRATION_CONFIRM_HOURS`. Without `PGDAS_EMAIL_HOST` the registration page is closed.
- **Employees are invited.** With email configured, a Super User adding an employee sets no password: the person is emailed a link (`PGDAS_INVITATION_HOURS`, default 72) to confirm their address and choose a password, and cannot sign in until they do. An unconfirmed invitation can be resent from the employee's edit form. Without email, the administrator sets the password as before.
- **Email verification for existing accounts.** With email configured, an account whose address was never verified (accounts that existed before, or whose address was changed) is refused at sign-in even with the right password; a verification link is emailed (at most one every 5 minutes) and opening it and pressing Verify unlocks the account. Registration and invitation links verify the address themselves. If mail cannot reach someone: `python manage.py verify_email <address>` (or `--all`).

## Access by database, and the two gates

- **Levels per database.** A person is not "a viewer" or "an editor" overall: each database they may reach has its own level. *Viewer* can browse and export; *Editor* also adds, changes and deletes rows; *Designer* also creates, alters and drops objects and empties tables. Any other combination is *Custom* (Employees, Advanced). Databases with no level are hidden from them. The *Access* page of an employee lists every saved server and its databases, with a level per database or one level for a whole server.
- **Gate 1: PGDAS.** Every action is checked against the person's level on that exact server and database first. A refusal says "PGDAS blocked this", what the person's level is, and to ask a Super User.
- **Gate 2: PostgreSQL.** PGDAS then connects with the login saved on the server (or the optional restricted login of the grant), and PostgreSQL applies that login's privileges. If it refuses, the message says "PostgreSQL blocked this", names the login, and says PGDAS had allowed it. So a server saved with a read-only login stays read-only for everybody, Super Users included.
- The audit log records which gate stopped a refused SQL statement (`blocked_by`: `pgdas` or `postgresql`).
- Employee SQL is still limited by PGDAS to the reviewed statement forms and safe functions, whichever login is used; avoid saving a superuser login on servers where employees have access.

### Permissions beyond the level (Stage 2)

- **Run SQL** (per database, off by default): may type and run their own read-only SQL. Browsing, exporting and the screens do not need it.
- **Views, Sequences, Schemas**: part of *Designer*; they can also be ticked on their own under Advanced.
- **Functions, Triggers, Extensions**: ticked under Advanced, and they take effect **only when the assignment has its own restricted PostgreSQL login**. PGDAS cannot read what a function body, trigger or extension does, and with the server's saved login it would run with that login's full power, so PostgreSQL has to be the one limiting it. Without a restricted login PGDAS says so when it refuses. `SECURITY DEFINER` and `CREATE SCHEMA ... AUTHORIZATION` stay Super User only.
- **The screens follow the level for the database being viewed:** the data grid can be edited by someone who may insert, update or delete there, and the structure tools appear for someone who may create, alter or drop there. Each statement is still checked again when it is sent.
- Existing assignments keep working: when these permissions were added, existing grants were given Run SQL, and views and sequences where they already had create, alter or drop.

## When a remote database refuses PGDAS

The remote PostgreSQL decides who may connect: it must allow the address of the machine PGDAS runs on. When it does not, PGDAS says so in plain words, with the user, database and address filled in:
- **PostgreSQL refused this address** (`no pg_hba.conf entry`): the message names the address PostgreSQL saw and gives the exact `pg_hba.conf` line to add, the reload command, the `listen_addresses` setting and the firewall rule.
- **Timeout / refused / no route:** the address or port is wrong, PostgreSQL is not listening for outside connections, or a firewall does not allow PGDAS's address. Set `PGDAS_PUBLIC_IP` in `.env` so the message can show PGDAS's address when PostgreSQL does not report it.
- **Wrong user name or password**, and **host name not found**, are worded plainly too.

### Stage 3: editing for people who may edit, maintenance, server-wide access

- **The editing screens load for anyone who may edit.** The data grid, the review popup and the structure dialogs are loaded for Super Users and for anyone with a write permission on some database (before, only Super Users got them, so an Editor's permissions had no effect in the browser).
- **Free-form changes:** a person with the level for it types INSERT, UPDATE, DELETE, TRUNCATE, CREATE, ALTER or DROP in the SQL runner and goes through the same review popup as a Super User. The permission checks above apply to every statement. *Run SQL* only governs typing read queries.
- **Designers also get** constraints (add, drop, validate), column type and default changes, attaching and detaching partitions, and changing the column order (which needs create, alter, drop and insert on that database, because the table is rebuilt). **Still Super User only:** setting an owner, row-level security, and granting or revoking privileges, including while creating a table, because with PGDAS-side checks those would let a person hand out the saved login's own rights.
- **Maintenance** is a permission of its own (tick it per database on the Access page). It adds Vacuum, Analyze, Vacuum + analyze and Reindex buttons to a table's page, and lets `REINDEX` of an index, table or schema through the SQL review popup. Reindexing a whole database or the system catalogs stays with Super Users.
- **Server-wide access follows new databases.** On the Access page, "Also give this level on databases created later" keeps the level for every database of that server. New databases are picked up when the person signs in and by `python manage.py sync_access`, which you can put in a schedule (for example every 10 minutes). A database set to None while it is on stays out.

## Adding a server (popup) and SSH tunnels

- **Add server is a popup** with two tabs, *Connection* and *SSH tunnel*. **Test connection** connects with what was typed and saves nothing; **Save** is available only after a successful test of exactly those details (change any field and it switches off until the next test). The server also refuses to save details that did not pass a test in the last 15 minutes.
- **SSH tunnel:** for a database reachable only through an SSH server. PGDAS signs in to the SSH server (password, or a private key with an optional passphrase) and reaches PostgreSQL from there, so the host and port on the Connection tab are as the SSH server sees them (for example `127.0.0.1` when PostgreSQL runs on the SSH server). Backups (`pg_dump`) use the tunnel too.
- **Security:** the SSH server's key is remembered the first time and must be the same afterwards (a changed key is refused with an explanation). The SSH password or key and passphrase are stored encrypted. On a shared installation the SSH server itself must pass the address rule (`PGDAS_SERVER_NETWORKS` / `PGDAS_ALLOWED_SERVER_HOSTS`); the PostgreSQL host behind it is looked up by the SSH server, so it may be a private address there.
- Needs the `paramiko` package: `pip install -r requirements.txt`.

### SSH key: paste or choose a file, and "ask for the passphrase"

- The SSH tab accepts the private key by **pasting** it or by **choosing a file** (read in the browser; only its text is kept, encrypted).
- **Ask for the passphrase (do not store it):** the passphrase typed in the popup is used for the test and to unlock the server, and is not saved with it. A server set this way shows **locked** or **unlocked** with an Unlock / Lock button (Servers list and the server's page, Super Users only). Unlocking asks for the passphrase, checks that it opens the key, and keeps it encrypted for `PGDAS_SSH_UNLOCK_HOURS` (default 8) before deleting it. While locked, connections through that tunnel fail with a message saying a Super User must unlock it, so scheduled backups and alerts for that server pause until someone unlocks it. During the unlock window the passphrase is stored like any other secret; afterwards it is gone.

- **Connection string:** the Add server popup has a box to paste one (`postgresql://user:password@host:5432/db?sslmode=require`, `jdbc:postgresql://…`, or `host=… port=… user=… password='…'`). It is read in the browser and fills in host, port, user, password and SSL mode; the database name and other options are left out, and the string itself is cleared and never saved.

### The server popup, four tabs (Add and Edit)

- **General:** name and comments. **Connection:** host, port, *Database to connect to first* (optional; empty = PGDAS picks one the login can open), user name, password, **Save password**, **Kerberos authentication** and SSL mode. **SSH tunnel:** as above. **Connection string:** paste one to fill the Connection tab, and copy the current one (password hidden).
- With an SSH tunnel on, the Connection tab's Host is labelled "as seen from the SSH server". A tab with a problem gets a red dot and opens by itself when you press Test or Save.
- **Edit** opens the same popup. Passwords and keys are never sent to the browser; leaving one blank keeps the saved one. Saving needs a new passing test only when something that changes how PGDAS connects was changed or a secret was typed; renaming or editing comments needs none.
- **Save password off:** the password is used for the test and then not stored. The server shows locked/unlocked with Unlock / Lock (Super Users); unlocking asks for the password (and the SSH key passphrase, if that is not saved either), tests it with a real connection and keeps it, encrypted, for `PGDAS_SSH_UNLOCK_HOURS` (default 8). While locked, backups and alerts for that server pause.
- **Kerberos:** off unless the person who runs PGDAS sets `PGDAS_KERBEROS=1`. PGDAS then signs in to PostgreSQL with the Kerberos identity of the machine it runs on (its ticket cache or keytab: `KRB5CCNAME` / `KRB5_CLIENT_KTNAME`), with no password; the user name is usually the principal and the service name defaults to `postgres`. On a shared installation every organization would use that one identity, so `manage.py check` warns (W006). PGDAS passes the service name and GSSAPI settings to PostgreSQL's client library; it needs a PostgreSQL client library built with GSSAPI (the usual Linux packages are) and a Kerberos setup on the machine.

## Monitoring dashboards (free for every organization)

- **Dashboards** (menu, Super Users) draws time-series charts from PostgreSQL's own statistics, for every saved server and optionally one database, for the last 1 hour to 14 days. **No agent**: nothing is installed on the monitored server; PGDAS samples with ONE connection per server and a few short read-only queries (each limited to `PGDAS_WATCH_SAMPLE_TIMEOUT_MS`).
- **What is shown:** transactions per second, rollbacks, statements per second and average statement time (with `pg_stat_statements`), row activity, buffer cache hit ratio, connections by state, connection slots in use, blocked sessions and waiting locks, longest transaction/query/idle-in-transaction, time sessions spend working and sessions that ended badly (PostgreSQL 14+), deadlocks, conflicts and checksum failures, temporary files, size, WAL per second and on disk, checkpoints (scheduled vs requested), buffers written by checkpointer / background writer / backends, disk wait time, `pg_stat_io` (PostgreSQL 16+), transaction-ID age against the wraparound limit, autovacuum workers and prepared transactions, replication lag in bytes and seconds, replication slots (WAL kept), plus tables of the costliest statements, per-database figures, standbys, slots and the settings that explain the charts.
- **Versions:** the collector chooses its queries for the server's version (PostgreSQL 12 to 18: for example the checkpointer moved to its own view in 17, session statistics arrived in 14, `pg_stat_io` in 16). A panel the server cannot provide says why. A group the login may not read is skipped and listed, never a failed sample. Counters are stored cumulative and turned into rates when drawn; a restart or statistics reset leaves a gap instead of a wrong number.
- **Built for load:** `manage.py run_watch` (put it in cron every minute) samples only servers that are *due* (`PGDAS_WATCH_INTERVAL_SECONDS`, default 300, with a small per-server offset so they do not all arrive together), in parallel (`PGDAS_WATCH_WORKERS`), with a lease so runs never overlap. A server that does not answer is retried less and less often (doubling up to `PGDAS_WATCH_MAX_BACKOFF_SECONDS`); a locked server is skipped; one dead server never delays the others. Old samples are deleted in small batches (`PGDAS_WATCH_METRIC_KEEP_DAYS`, default 14). The page answers from a 20-second cache, and a long period is averaged into at most 240 points, so it stays quick however much history there is.
- **Operator control:** `python manage.py organizations --monitoring off NAME` stops sampling for one organization (and `on` restores it); `manage.py organizations` lists who is on or off.

- **Live strip and refresh:** the top of the Dashboards page reads the server directly each time the page refreshes (choose Off, 10 s, 30 s or 1 min), turns the counters into rates between two readings, and draws transactions per second and sessions since you opened the page. The charts below come from samples, so they change only when a new sample arrives (every `PGDAS_WATCH_INTERVAL_SECONDS`, default 300; use 60 for a finer picture). Live readings are cached for 8 seconds per server, so many viewers cost a server one reading, not many, and nothing is read while the tab is hidden.

## Alerts per organization

- **Where alerts go.** Each organization sets its own recipients and webhook on **Alert notifications** (Monitoring, Alerts & trends; Super Users). The alerts of its servers go only there; no other organization sees them. An organization with nothing set: on a **dedicated** installation the installation's own list in `.env` (`PGDAS_ALERT_EMAIL_TO`, `PGDAS_ALERT_WEBHOOK_URL`) is used as before; on a **shared** installation nothing is sent (the alerts show in PGDAS only), because that list belongs to the person who runs PGDAS.
- **Recipients are confirmed by their owners.** A new address receives a link and gets alerts only after its owner opens it and presses Confirm, so PGDAS cannot be used to send alerts to an address that is not the sender's. An address of a verified member of the organization is confirmed at once. Every alert email ends with a link that removes that address. Up to `PGDAS_ALERT_MAX_RECIPIENTS` (10) per organization.
- **Webhooks are checked.** On a shared installation a webhook must use https and be on the public internet (the same rule as saved servers), redirects are not followed, and the connection goes to the address that was checked, not to a fresh DNS answer. Only the host of the address is ever shown or logged. The installation's own webhook (in `.env`) is trusted as before.
- **Limits.** An organization can send at most `PGDAS_ALERT_MAX_PER_HOUR` (30) messages an hour; the rest wait for the next run and the refusal is audited. Links in alert emails use `PGDAS_PUBLIC_URL` (or the first CSRF trusted origin / allowed host).
- The sender in `PGDAS_ALERT_EMAIL_FROM` may be written the natural way, for example `pgdas.org <no-reply@pgdas.org>`; PGDAS quotes the display name properly (Django 6 refuses an unquoted name with a dot).

## Table & index health

**Monitoring, Table & index health** (Super Users) reads one database on demand (nothing is installed, nothing is changed) and answers: which tables need vacuuming, which indexes are never used, duplicated or broken, and how close each table is to a forced vacuum.
- **Findings** are ranked (critical, warning, note), each with the reason in plain words and the SQL that deals with it (Copy). VACUUM / ANALYZE findings also have **Run it now**, which uses the Maintenance permission and is audited.
  - *Dead rows* (20%+ of a table, 1,000+ rows; critical at 50% and 100,000 rows), *stale statistics*, *never vacuumed*, *transaction-ID age* (warning at half the forced-vacuum limit, critical at 80%), *invalid indexes* (a failed CREATE INDEX CONCURRENTLY), *unused indexes* (never scanned since the statistics were reset at least 7 days ago, 1 MB or more, not unique, not a primary key, not behind a constraint), *duplicate indexes* (same columns, order and conditions; the primary key or most used one is kept), and notes for tables read in full again and again, low in-memory reads, few cheap (HOT) updates, and no primary key.
- **Tables** (size split into table, indexes and toast, rows, dead rows, last vacuum and analyze, full scans against index use, updates and HOT share, forced-vacuum age, in-memory share) and **indexes** (size, times used, last used on PostgreSQL 16+, kind) are sortable. Vacuums running now are shown.
- **Measure** (with the `pgstattuple` extension) gives the exact dead and free space of one table; tables over 2 GB are refused because it reads the whole table. Without the extension the dead-row figures are PostgreSQL's estimates.
- Light on the monitored server: one connection, a few statistics queries with a time limit, the biggest 50, 150 or 300 tables only, and the answer is cached for a minute per database.

## Setup check

**Employees, Setup check** (Super Users) says in plain words what is set up, what is missing and how to fix each thing: servers, locked servers and servers that did not answer, monitoring, backup schedules, alert recipients, your own verified email, and a **Send a test email to me** button (five an hour) that proves outgoing email. The worst problems come first. On a **dedicated** installation it also shows the machine: debug off, secret and encryption keys, allowed hosts, HTTPS origins and secure cookies, the HTTPS proxy setting, where PGDAS keeps its data, the mail server, the public address, the data and backup folders, `pg_dump`, when `run_watch` and `run_backups` last ran (with the cron line or Task Scheduler task to add), and every warning of `manage.py check`. On a **shared** installation those machine settings are not shown to organizations: the person who runs PGDAS reads them on the host with `python manage.py readiness` (add `--problems` to see only what needs attention).

## Dashboards and table & index health for employees

Anyone who may read a database sees **Dashboards** and **Table & index health** for the databases they have access to, and nothing else: connections, transactions, cache hit, size, session states, trouble counters and transaction ID age of that database. Server-wide figures (other databases, total connections, WAL, replication, statements, settings), the live strip, "Sample now" and Alerts stay with Super Users. "Run it now" and "Measure" on the health page need the Maintenance permission on that database.

## Alert limits per server

Monitoring, Alert limits per server (Super Users). For each server a Super User can set when an alert starts: seconds blocked by a lock, idle in a transaction, a query running, percent of connections used, database growth percent and minimum growth in MB. A field left empty uses the installation's value (the `PGDAS_WATCH_*` settings); "Use the installation's values" clears the server's own. Changes are audited and apply to the next check.
