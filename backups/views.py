from access_control import runtime
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from audit.models import record
from explorer import pg
from explorer.pg import PgError
from servers.models import ServerConnection

from . import dump
from .models import Backup, BackupSchedule

staff_required = user_passes_test(lambda user: user.is_authenticated)


def _back():
    return redirect("backup_list")


def _options(request):
    return dump.parse_options(request.POST.getlist("schemas"), request.POST.get("tables", ""), request.POST.get("skip_data", ""),
                              request.POST.get("compression", ""), request.POST.get("format", ""))


@login_required
@staff_required
def backup_list(request):
    return render(request, "backups/list.html", {
        "backups": runtime.backups().select_related("created_by")[:200],
        "schedules": BackupSchedule.objects.filter(server__in=runtime.servers()).select_related("server") if runtime.is_admin() else BackupSchedule.objects.none(),
        "servers": runtime.servers(),
        "restore_word": dump.RESTORE_WORD,
    })


@login_required
@staff_required
def database_choices(request):
    """The databases of one saved server, for the dropdowns on the Backups page."""
    server = get_object_or_404(ServerConnection, pk=request.GET.get("server") or 0)
    try:
        with pg.connect(server) as conn:
            from access_control.policy import filter_databases
            names = [d["name"] for d in filter_databases(request.user, server, pg.list_databases(conn)) if d["name"] != "template0"]
    except PgError as error:
        return JsonResponse({"error": str(error)}, status=502)
    return JsonResponse({"databases": names})


@login_required
@staff_required
def schema_choices(request):
    """The schemas of one database (not the system ones), for the checkboxes under Options."""
    server = get_object_or_404(ServerConnection, pk=request.GET.get("server") or 0)
    database = request.GET.get("database", "").strip()
    if not database:
        return JsonResponse({"schemas": []})
    try:
        with pg.connect(server, database) as conn:
            names = [r[0] for r in conn.execute("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' "
                                                "AND nspname <> 'information_schema' ORDER BY 1").fetchall()]
    except PgError as error:
        return JsonResponse({"error": str(error)}, status=502)
    return JsonResponse({"schemas": names})


@login_required
@staff_required
@require_POST
def backup_create(request):
    server = get_object_or_404(ServerConnection, pk=request.POST.get("server") or 0)
    database = request.POST.get("database", "").strip()
    if not database:
        messages.error(request, "Give the database to back up.")
        return _back()
    try:
        options = _options(request)
    except PgError as error:
        messages.error(request, str(error))
        return _back()
    try:
        server = runtime.execution_server(server, database)
        with pg.connect(server, database):
            pass  # Validate the restricted execution role before launching pg_dump.
    except PgError as error:
        messages.error(request, str(error))
        record(request.user, "backup.create", server, str(error), ok=False, payload={"database": database})
        return _back()
    backup = dump.make_backup(server, database, request.user, options=options)
    if backup.status == "ok":
        messages.success(request, f"Backed up {database} ({backup.size:,} bytes)" + (f", {backup.options_text}." if backup.options else "."))
    else:
        messages.error(request, f"Backup of {database} failed: {backup.error}")
    return _back()


@login_required
@staff_required
def backup_download(request, pk):
    backup = get_object_or_404(Backup, pk=pk)
    if not backup.available:
        raise Http404("The backup file is not available.")
    record(request.user, "backup.download", backup.server, f"Downloaded backup #{backup.pk} of {backup.database}")
    return FileResponse(open(backup.path, "rb"), as_attachment=True, filename=backup.filename)


@login_required
@staff_required
@require_POST
def backup_delete(request, pk):
    backup = get_object_or_404(Backup, pk=pk)
    if request.POST.get("confirm", "") != backup.database:                    # the popup asks for it; the server insists too
        messages.error(request, f"Type the database name ({backup.database}) exactly to delete this backup. Nothing was deleted.")
        return _back()
    dump.delete_backup(backup, request.user)
    messages.success(request, "Backup deleted.")
    return _back()


@login_required
@staff_required
@require_POST
def backup_restore(request, pk):
    backup = get_object_or_404(Backup, pk=pk)
    if request.POST.get("confirm", "") != dump.RESTORE_WORD:
        messages.error(request, f"Type {dump.RESTORE_WORD} exactly to restore.")
        return _back()
    name = request.POST.get("new_name", "").strip()
    try:
        options = dump.parse_restore(request.POST.get("target", "new"), request.POST.get("only_schemas", ""),
                                     request.POST.get("structure_only") == "1", request.POST.get("keep_owners") == "1")
        warnings = dump.restore_backup(backup, name, request.user, options)
    except PgError as error:
        messages.error(request, f"Could not restore: {error}")
    else:
        left_out = backup.partial or options["schemas"]
        note = (" Something was left out, so anything that needed it may be missing; PostgreSQL's warnings follow." if left_out else "")
        where = "the existing empty database" if options["target"] == "empty" else "the new database"
        messages.success(request, f"Restored into {where} {name} ({dump.describe_restore(options)}).{note}" + (f" PostgreSQL said: {warnings[-600:]}" if warnings else ""))
    return _back()


@login_required
@staff_required
def backup_contents(request, pk):
    """What a backup file holds (schemas, tables and whether their rows are in it), to choose what to restore."""
    backup = get_object_or_404(runtime.backups(), pk=pk)
    try:
        held = dump.contents(backup)
    except PgError as error:
        messages.error(request, f"Could not read the backup: {error}")
        return _back()
    return render(request, "backups/contents.html", {"backup": backup, "held": held})


@login_required
@staff_required
@require_POST
def schedule_save(request):
    server = get_object_or_404(ServerConnection, pk=request.POST.get("server") or 0)
    database = request.POST.get("database", "").strip()
    try:
        every, keep = int(request.POST.get("every_hours", "")), int(request.POST.get("keep", ""))
    except ValueError:
        every = keep = 0
    if not database or every < 1 or keep < 1:
        messages.error(request, "Give a database, a number of hours of at least 1, and how many backups to keep (at least 1).")
        return _back()
    try:
        options = _options(request)
    except PgError as error:
        messages.error(request, str(error))
        return _back()
    BackupSchedule.objects.update_or_create(server=server, database=database,
                                            defaults={"every_hours": every, "keep": keep, "enabled": True, "options": options})
    record(request.user, "backup.schedule", server, f"Scheduled backup of {database} every {every} h, keeping {keep}")
    messages.success(request, f"{database} will be backed up every {every} hour{'s' if every != 1 else ''}, keeping the newest {keep}. "
                              "Run `manage.py run_backups` regularly (or with --loop) to make it happen.")
    return _back()


@login_required
@staff_required
@require_POST
def schedule_delete(request, pk):
    schedule = get_object_or_404(BackupSchedule, pk=pk)
    record(request.user, "backup.schedule", schedule.server, f"Removed the schedule for {schedule.database}")
    schedule.delete()
    messages.success(request, "Schedule removed. Existing backups are kept.")
    return _back()
