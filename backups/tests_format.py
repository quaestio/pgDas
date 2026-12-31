"""Backups as a plain .sql script: made, downloaded, restored with psql. Real pg_dump and psql."""
from django.urls import reverse
from pgdas.testing import TestCase

from explorer import pg
from explorer.tests import admin_connect

from . import dump
from .tests import NEW_DB, BackupFixture


class SqlBackupTests(BackupFixture, TestCase):
    def rows(self, sql):
        with admin_connect(NEW_DB) as conn:
            return conn.execute(sql).fetchall()

    def make(self, **kwargs):
        backup = dump.make_backup(self.server, self.db, self.staff, options=dump.parse_options(file_format="sql", **kwargs))
        self.assertEqual(backup.status, "ok", backup.error)
        return backup

    def test_the_file_is_readable_sql_and_restores_with_its_rows(self):
        backup = self.make()
        self.assertTrue(backup.filename.endswith(".sql"))
        self.assertIn("CREATE TABLE pgdas_w.logged", backup.path.read_text(encoding="utf-8"))
        dump.restore_backup(backup, NEW_DB, self.staff)
        self.assertEqual(self.rows("SELECT count(*) FROM pgdas_w.logged"), [(2,)])

    def test_only_some_tables_restore_with_their_schema(self):
        backup = self.make(tables="pgdas_w.logged")
        dump.restore_backup(backup, NEW_DB, self.staff)
        self.assertEqual(self.rows("SELECT count(*) FROM pgdas_w.logged"), [(2,)])

    def test_choices_a_script_cannot_do_are_refused(self):
        backup = self.make()
        for options in (dump.parse_restore(schemas="pgdas_w"), dump.parse_restore(structure_only=True), dump.parse_restore(keep_owners=True)):
            with self.assertRaisesRegex(pg.PgError, "restored as a whole"):
                dump.restore_backup(backup, NEW_DB, self.staff, options)
        with self.assertRaisesRegex(pg.PgError, "Compression is for"):
            dump.parse_options(compression="5", file_format="sql")
        with self.assertRaisesRegex(pg.PgError, "file type"):
            dump.parse_options(file_format="exe")

    def test_the_page_offers_both_types_and_the_form_uses_the_choice(self):
        self.assertContains(self.client.get(reverse("backup_list")), 'name="format"')
        self.client.post(reverse("backup_create"), {"server": self.server.pk, "database": self.db, "format": "sql"})
        page = self.client.get(reverse("backup_list"))
        self.assertContains(page, "SQL script")
        self.assertNotContains(page, ">Contents</a>")
