"""The second copy of a backup: to a folder, and over SFTP to a small SSH server running inside the test."""
import os
import socket
import tempfile
import threading
from pathlib import Path

import paramiko
from django.test import override_settings
from django.urls import reverse
from pgdas.testing import TestCase

from audit.models import AuditEntry

from . import dump
from .models import BackupSchedule
from .tests import BackupFixture


class Handle(paramiko.SFTPHandle):
    def stat(self):
        return paramiko.SFTPAttributes.from_stat(os.fstat((self.readfile or self.writefile).fileno()))


class Files(paramiko.SFTPServerInterface):
    """Serves one temporary folder as /store."""

    def __init__(self, server, root):
        super().__init__(server)
        self.root = root

    def local(self, path):
        return os.path.join(self.root, os.path.basename(path))

    def open(self, path, flags, attr):
        handle = Handle(flags)
        handle.writefile = handle.readfile = open(self.local(path), "w+b")
        return handle

    def stat(self, path):
        try:
            return paramiko.SFTPAttributes.from_stat(os.stat(self.local(path)))
        except OSError:
            return paramiko.SFTP_NO_SUCH_FILE

    lstat = stat

    def posix_rename(self, old, new):
        os.replace(self.local(old), self.local(new))
        return paramiko.SFTP_OK

    def remove(self, path):
        os.remove(self.local(path))
        return paramiko.SFTP_OK


class Auth(paramiko.ServerInterface):
    def __init__(self, key):
        self.key = key

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        return paramiko.AUTH_SUCCESSFUL if key == self.key else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED


class CopyTests(BackupFixture, TestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def settings_for(self, target, **more):
        override = override_settings(BACKUP_COPY_TO=str(target), **more)
        override.enable()
        self.addCleanup(override.disable)

    def sftp_server(self):
        host_key, client_key = paramiko.ECDSAKey.generate(), paramiko.ECDSAKey.generate()
        store = self.folder / "store"
        store.mkdir()
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        transports = []
        self.addCleanup(lambda: [t.close() for t in transports])

        def serve():
            while True:
                try:
                    client, _ = listener.accept()
                except OSError:
                    return
                transport = paramiko.Transport(client)
                transports.append(transport)
                transport.add_server_key(host_key)
                transport.set_subsystem_handler("sftp", paramiko.SFTPServer, Files, str(store))
                transport.start_server(server=Auth(client_key))

        threading.Thread(target=serve, daemon=True).start()
        port = listener.getsockname()[1]
        key_file, known = self.folder / "key", self.folder / "known_hosts"
        client_key.write_private_key_file(str(key_file))
        known.write_text(f"[127.0.0.1]:{port} {host_key.get_name()} {host_key.get_base64()}\n")
        return f"sftp://backup@127.0.0.1:{port}/store", store, str(key_file), known

    def test_a_folder_gets_the_copy_and_deleting_removes_both(self):
        self.settings_for(self.folder)
        backup = dump.make_backup(self.server, self.db, self.staff)
        self.assertIsNotNone(backup.copied_at, backup.copy_error)
        self.assertEqual((self.folder / backup.filename).read_bytes(), backup.path.read_bytes())
        name = backup.filename
        dump.delete_backup(backup, self.staff)
        self.assertFalse((self.folder / name).exists())

    def test_a_missing_folder_keeps_the_backup_and_it_is_tried_again(self):
        target = self.folder / "not-mounted"
        self.settings_for(target)
        backup = dump.make_backup(self.server, self.db, self.staff)
        self.assertEqual(backup.status, "ok")
        self.assertIn("does not exist", backup.copy_error)
        self.assertFalse(target.exists())
        self.assertTrue(AuditEntry.objects.filter(action="backup.copy", ok=False).exists())
        self.assertContains(self.client.get(reverse("backup_list")), "copy failed")
        target.mkdir()
        dump.run_due()
        backup.refresh_from_db()
        self.assertIsNotNone(backup.copied_at)
        self.assertEqual(backup.copy_error, "")

    def test_sftp_sends_and_removes_the_file(self):
        url, store, key, known = self.sftp_server()
        self.settings_for(url, BACKUP_COPY_KEY=key, BACKUP_COPY_KNOWN_HOSTS=str(known))
        backup = dump.make_backup(self.server, self.db, self.staff)
        self.assertIsNotNone(backup.copied_at, backup.copy_error)
        self.assertEqual((store / backup.filename).read_bytes(), backup.path.read_bytes())
        self.assertEqual(sorted(p.name for p in store.iterdir()), [backup.filename])
        name = backup.filename
        dump.delete_backup(backup, self.staff)
        self.assertFalse((store / name).exists())

    def test_sftp_refuses_a_server_it_does_not_know(self):
        url, store, key, known = self.sftp_server()
        known.write_text("")
        self.settings_for(url, BACKUP_COPY_KEY=key, BACKUP_COPY_KNOWN_HOSTS=str(known))
        backup = dump.make_backup(self.server, self.db, self.staff)
        self.assertIsNone(backup.copied_at)
        self.assertIn("known_hosts", backup.copy_error)
        self.assertEqual(list(store.iterdir()), [])

    def test_old_scheduled_copies_are_removed_with_the_backups(self):
        self.settings_for(self.folder)
        schedule = BackupSchedule.objects.create(server=self.server, database=self.db, keep=1)
        for _ in range(2):
            dump.make_backup(self.server, self.db, None, "scheduled")
        dump.apply_retention(schedule)
        self.assertEqual(len(list(self.folder.iterdir())), 1)
