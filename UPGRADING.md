# Upgrading PGDAS

Read the [changelog](CHANGELOG.md) for what each version changes. Your version is shown in the footer of every page.

Upgrading changes only PGDAS's own database. Nothing is changed on the PostgreSQL servers you manage.

## 1.1.0 to 1.2.0

No database changes and no new Python packages are needed, but back up first as below.

1. Stop PGDAS and back up PGDAS's own database and `.env` (see step 1 of the next section).
2. `git fetch --tags` and `git checkout v1.2.0` (or download the v1.2.0 source and keep your `.env` and `data/`).
3. Run `pip install -r requirements.txt` and `python manage.py collectstatic --noinput`; running `python manage.py migrate` is harmless.
4. Start PGDAS. The footer shows **Version: 1.2.0**.

Going back is just checking out v1.1.0 again; nothing in the database changed.

## 1.0.0 to 1.1.0

Allow a few minutes with PGDAS stopped. The Python packages are the same as in 1.0.0.

### 1. Stop PGDAS and back up

Stop the web server and pause the `run_watch` and `run_backups` jobs (cron or Task Scheduler). Then back up:

- **PGDAS's own database.** PostgreSQL (use your own `PGDAS_APP_DB_*` values):

  ```bash
  pg_dump -Fc -h localhost -U pgdas_app -f pgdas-before-1.1.0.dump pgdas_identity
  ```

  SQLite: copy `data/pgdas.sqlite3` (or the file in `PGDAS_SQLITE_PATH`), with any `-wal` and `-shm` files beside it.
- **`.env`.** Without its keys the saved server passwords cannot be read.

### 2. Get the new version

With git:

```bash
git fetch --tags
git checkout v1.1.0
```

Without git, download the source of v1.1.0 from the [releases page](https://github.com/quaestio/pgDas/releases) and keep your
`.env` and `data/` folder.

### 3. Update

Run these with the virtual environment's Python:

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
```

`migrate` is required. It adds saved SQL statements, alert recipients and webhooks, and alert limits per server. Without it some
pages, including the home page, cannot load.

### 4. Start and check

Start PGDAS, switch the two scheduled jobs back on, then run:

```bash
python manage.py readiness
```

The footer should show **Version: 1.1.0**. **Employees, Setup check** shows the same checks in the browser.

### Check these after upgrading

- **Shared installations (`PGDAS_MODE=shared`): alerts stop until recipients are set.** Each organization's Super User opens
  **Alerts & trends**, then **Alert notifications**, and adds recipients (each confirms by email) or a webhook. Until then its
  alerts show in PGDAS only.
- **Dedicated installations (the default):** alerts keep going to `PGDAS_ALERT_EMAIL_TO` and `PGDAS_ALERT_WEBHOOK_URL`. If you
  set recipients or a webhook on **Alert notifications**, those replace them.
- **Employees** now see Dashboards and Table & index health for the databases they have access to.
- **Data grid:** people with only some of *insert*, *update* and *delete* can now do only those. Review their access, and the
  audit log if it matters what they did before.

### Optional new settings in `.env`

| Setting | Default | Meaning |
|---|---|---|
| `PGDAS_PUBLIC_URL` | the first CSRF trusted origin, then the first allowed host | The address that links in alert emails point to |
| `PGDAS_ALERT_MAX_PER_HOUR` | 30 | Alert messages one organization can send in an hour |
| `PGDAS_ALERT_MAX_RECIPIENTS` | 10 | Email addresses one organization may have |

### Docker

Instead of steps 2 to 4, after backing up:

```bash
git fetch --tags
git checkout v1.1.0
docker compose --profile postgres up -d --build
```

The container runs `migrate` when it starts. Leave out `--profile postgres` if you do not use the `db` service. To go back with
Docker, run the three `migrate` commands below with `docker compose exec pgdas` before checking out `v1.0.0` and building again.

### Going back to 1.0.0

Going back removes what 1.1.0 stored: saved SQL statements, alert recipients and webhooks, and alert limits per server. Stop
PGDAS, and **while the 1.1.0 files are still in place** run:

```bash
python manage.py migrate watch 0003
python manage.py migrate access_control 0008
python manage.py migrate explorer zero
git checkout v1.0.0
pip install -r requirements.txt
python manage.py collectstatic --noinput
```

Then start PGDAS. Alternatively, restore the backup from step 1 and check out `v1.0.0`; anything done after the backup, including
audit log entries, is then lost.

## Earlier versions

1.0.0 is the first release. From an unreleased development copy, follow the steps above.
