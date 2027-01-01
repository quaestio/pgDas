"""A second copy of each backup somewhere else: a folder (another disk, a network share) or another server over SFTP.

Set by whoever runs the machine, in the environment (never in the web pages):
PGDAS_BACKUP_COPY_TO = a folder that already exists, or sftp://user@host[:port]/absolute/folder
For SFTP: PGDAS_BACKUP_COPY_KEY (private key file), and the server's host key must already be in the known_hosts file.
"""
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.conf import settings
from django.utils import timezone

from audit.models import record

TIMEOUT = 30


class CopyError(Exception):
    pass


def enabled():
    return bool(settings.BACKUP_COPY_TO)


@contextmanager
def _sftp(url):
    import paramiko
    parts = urlsplit(url)
    if not parts.hostname or not parts.username or len(parts.path) < 2 or parts.password:
        raise CopyError("PGDAS_BACKUP_COPY_TO must look like sftp://user@host/folder (no password in it: use a key).")
    if not settings.BACKUP_COPY_KEY:
        raise CopyError("Set PGDAS_BACKUP_COPY_KEY to the private key file for the SFTP copy.")
    client = paramiko.SSHClient()                                      # unknown host keys are refused (paramiko's default)
    known = Path(settings.BACKUP_COPY_KNOWN_HOSTS or Path.home() / ".ssh" / "known_hosts")
    if known.is_file():
        client.load_host_keys(str(known))
    try:
        client.connect(parts.hostname, port=parts.port or 22, username=unquote(parts.username), key_filename=settings.BACKUP_COPY_KEY,
                       passphrase=settings.BACKUP_COPY_KEY_PASSPHRASE or None, look_for_keys=False, allow_agent=False,
                       timeout=TIMEOUT, banner_timeout=TIMEOUT, auth_timeout=TIMEOUT)
        with client.open_sftp() as sftp:
            sftp.get_channel().settimeout(TIMEOUT * 4)
            yield sftp, unquote(parts.path).rstrip("/")
    finally:
        client.close()


def _send(path):
    target = settings.BACKUP_COPY_TO
    if target.lower().startswith("sftp://"):
        with _sftp(target) as (sftp, folder):
            final = f"{folder}/{path.name}"
            sftp.put(str(path), final + ".part")                       # put() checks the size that arrived
            sftp.posix_rename(final + ".part", final)
        return
    folder = Path(target)
    if not folder.is_dir():                                            # never created: a missing mount must not fill the local disk
        raise CopyError(f"The copy folder {folder} does not exist.")
    if folder.resolve() == path.parent.resolve():
        raise CopyError("The copy folder is the backup folder itself.")
    part = folder / (path.name + ".part")
    try:
        shutil.copyfile(path, part)
        os.replace(part, folder / path.name)
    finally:
        part.unlink(missing_ok=True)


def copy(backup, user=None):
    """Copy a finished backup. A failure never spoils the backup itself: it is noted on it and tried again by run_backups."""
    if not enabled() or not backup.available:
        return
    try:
        _send(backup.path)
        backup.copied_at, backup.copy_error = timezone.now(), ""
    except Exception as error:
        backup.copied_at, backup.copy_error = None, (str(error) or type(error).__name__)[:500]
    backup.save(update_fields=["copied_at", "copy_error"])
    record(user, "backup.copy", backup.server,
           f"Copy of {backup.filename} " + ("made" if backup.copied_at else "failed (see the Backups page)"), ok=bool(backup.copied_at))


def remove(backup):
    """Delete the copy of a backup that is being deleted. Best effort: the local delete goes ahead either way."""
    if not backup.copied_at or not backup.filename or not enabled():
        return True
    target = settings.BACKUP_COPY_TO
    try:
        if target.lower().startswith("sftp://"):
            with _sftp(target) as (sftp, folder):
                sftp.remove(f"{folder}/{backup.filename}")
        else:
            (Path(target) / backup.filename).unlink(missing_ok=True)
    except Exception:
        return False
    return True
