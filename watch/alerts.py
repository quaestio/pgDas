"""Alerts worked out when the page is opened (and by `run_watch`, which sends the new ones: see notify.py). Each is a plain
statement of what is wrong, with a stable `key` so the same problem is recognised when its numbers change."""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from backups.models import Backup, BackupSchedule
from explorer import pg

from .models import AlertThreshold, SizeSample

CRITICAL, WARNING = "critical", "warning"


# name: (installation setting, smallest, largest) -- what a Super User may set for one server
LIMITS = {"blocked_seconds": ("WATCH_BLOCKED_SECONDS", 1, 86400), "idle_tx_seconds": ("WATCH_IDLE_TX_SECONDS", 10, 86400),
          "slow_seconds": ("WATCH_SLOW_SECONDS", 10, 86400), "connections_percent": ("WATCH_CONNECTIONS_PERCENT", 10, 100),
          "growth_percent": ("WATCH_GROWTH_PERCENT", 1, 1000), "growth_min_bytes": ("WATCH_GROWTH_MIN_BYTES", 0, 1 << 50)}


def limits(server):
    """The limits that apply to this server: its own where set, the installation's elsewhere."""
    own = AlertThreshold.objects.filter(server=server).first()
    return {name: (getattr(own, name, None) if getattr(own, name, None) is not None else getattr(settings, setting))
            for name, (setting, _low, _high) in LIMITS.items()}


def _alert(level, title, detail="", key=""):
    return {"level": level, "title": title, "detail": detail, "key": key}


def _minutes(seconds):
    return f"{seconds / 60:.0f} min" if seconds < 5400 else f"{seconds / 3600:.1f} h"


def live(server):
    """Problems visible right now on the server itself."""
    found = []
    limit_of = limits(server)
    try:
        with pg.connect(server) as conn:
            blocked, waiting = conn.execute(
                "SELECT count(*), max(extract(epoch FROM now() - query_start)) FROM pg_stat_activity "
                "WHERE cardinality(pg_blocking_pids(pid)) > 0").fetchone()
            if blocked and (waiting or 0) >= limit_of["blocked_seconds"]:
                found.append(_alert(CRITICAL, f"{blocked} session{'s are' if blocked != 1 else ' is'} blocked by locks",
                                    f"The longest has waited {_minutes(waiting)}. Open Monitor to see who blocks whom.", "blocked"))
            idle, oldest = conn.execute(
                "SELECT count(*), max(extract(epoch FROM now() - xact_start)) FROM pg_stat_activity "
                "WHERE state LIKE 'idle in transaction%%' AND now() - xact_start > make_interval(secs => %s)",
                (limit_of["idle_tx_seconds"],)).fetchone()
            if idle:
                found.append(_alert(WARNING, f"{idle} session{'s have' if idle != 1 else ' has'} been idle in a transaction too long",
                                    f"The oldest for {_minutes(oldest)}. Such sessions hold locks and stop clean-up.", "idle_tx"))
            slow, longest = conn.execute(
                "SELECT count(*), max(extract(epoch FROM now() - query_start)) FROM pg_stat_activity "
                "WHERE state = 'active' AND backend_type = 'client backend' AND pid <> pg_backend_pid() "
                "AND now() - query_start > make_interval(secs => %s)", (limit_of["slow_seconds"],)).fetchone()
            if slow:
                found.append(_alert(WARNING, f"{slow} quer{'ies have' if slow != 1 else 'y has'} run for over {_minutes(limit_of['slow_seconds'])}",
                                    f"The longest for {_minutes(longest)}.", "slow_query"))
            used, limit = conn.execute("SELECT count(*), current_setting('max_connections')::int FROM pg_stat_activity "
                                       "WHERE backend_type = 'client backend'").fetchone()
            if used * 100 >= limit * limit_of["connections_percent"]:
                found.append(_alert(CRITICAL if used >= limit - 3 else WARNING, f"{used} of {limit} connections are in use",
                                    "When all are taken, new connections are refused.", "connections"))
    except pg.PgError as error:
        found.append(_alert(CRITICAL, "The server cannot be reached", str(error), "unreachable"))
    return found


def growth(server, now=None):
    """Databases that grew faster than WATCH_GROWTH_PERCENT over the last 7 days (and by a worthwhile amount)."""
    now = now or timezone.now()
    since = now - timedelta(days=7)
    found = []
    limit_of = limits(server)
    names = SizeSample.objects.filter(server=server, taken_at__gte=since).order_by().values_list("database", flat=True).distinct()
    for name in names:
        points = list(SizeSample.objects.filter(server=server, database=name, taken_at__gte=since).order_by("taken_at"))
        first, last = points[0], points[-1]
        if len(points) < 2 or last.taken_at - first.taken_at < timedelta(hours=12) or not first.size:
            continue                                           # too little history to call it a trend
        grew = last.size - first.size
        percent = grew * 100 / first.size
        if percent >= limit_of["growth_percent"] and grew >= limit_of["growth_min_bytes"]:
            found.append(_alert(WARNING, f"{name} grew by {percent:.0f}% in {(last.taken_at - first.taken_at).days or 1} day(s)",
                                f"From {pg.size_text(first.size)} to {pg.size_text(last.size)}.", f"growth:{name}"))
    return found


def backups(server, now=None):
    """Failed or overdue scheduled backups, and a failed latest manual backup."""
    now = now or timezone.now()
    found = []
    for schedule in BackupSchedule.objects.filter(server=server, enabled=True):
        latest = Backup.objects.filter(server=server, database=schedule.database, kind="scheduled").first()
        if latest and latest.status == "failed":
            found.append(_alert(CRITICAL, f"The last scheduled backup of {schedule.database} failed", latest.error[:300], f"backup_failed:{schedule.database}"))
        overdue_after = timedelta(hours=schedule.every_hours * 2)
        reference = schedule.last_run or schedule.created_at
        if now - reference > overdue_after:
            found.append(_alert(WARNING, f"The backup of {schedule.database} is overdue",
                                f"It should run every {schedule.every_hours} h but the last run was "
                                f"{'never' if not schedule.last_run else _minutes((now - schedule.last_run).total_seconds()) + ' ago'}. "
                                "Is `manage.py run_backups` still being run?", f"backup_overdue:{schedule.database}"))
    return found


def evaluate(server):
    alerts = live(server)
    if alerts and alerts[0]["key"] == "unreachable":
        return alerts                                           # nothing else can be known about it
    return alerts + growth(server) + backups(server)
