"""Restore options: only some schemas or tables, structure only, an existing empty database, owners, and what a backup holds."""
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from pgdas.testing import TestCase

from audit.models import AuditEntry
from explorer import pg
from explorer.tests import admin_connect

from . import dump
from .tests import NEW_DB, BackupFixture


class RestoreOptionsTests(BackupFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.backup = dump.make_backup(self.server, self.db, self.staff)

    def rows(self, sql):
        with admin_connect(NEW_DB) as conn:
            return conn.execute(sql).fetchall()

    def tables(self):
        return {f"{s}.{t}" for s, t in self.rows("SELECT schemaname, tablename FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')")}

    def create_empty(self):
        with admin_connect("postgres") as conn:
            conn.execute(f"CREATE DATABASE {NEW_DB}")

    def test_the_contents_of_a_backup_are_listed(self):
        held = dump.contents(self.backup)
        self.assertIn("pgdas_w", held["schemas"])
        self.assertIn(("pgdas_w", "logged", True), held["tables"])
        page = self.client.get(reverse("backup_contents", args=[self.backup.pk]))
        self.assertContains(page, "pgdas_w.logged")
        self.assertContains(page, "What is in this backup")

    def test_only_one_schema_can_be_restored_with_its_rows_keys_and_foreign_keys(self):
        dump.restore_backup(self.backup, NEW_DB, self.staff, dump.parse_restore(schemas="pgdas_w"))
        self.assertIn("pgdas_w.logged", self.tables())
        self.assertEqual(self.rows("SELECT count(*) FROM pgdas_w.logged"), [(2,)])
        self.assertEqual(self.rows("SELECT count(*) FROM pg_constraint WHERE conrelid IN ('pgdas_w.logged'::regclass, 'pgdas_w.child'::regclass) AND contype IN ('p', 'f')"), [(3,)])

    def test_structure_only_restores_the_tables_without_rows(self):
        dump.restore_backup(self.backup, NEW_DB, self.staff, dump.parse_restore(structure_only=True))
        self.assertIn("pgdas_w.parent", self.tables())
        self.assertEqual(self.rows("SELECT (SELECT count(*) FROM pgdas_w.parent) + (SELECT count(*) FROM pgdas_w.logged)"), [(0,)])

    def test_an_existing_empty_database_can_be_the_target(self):
        self.create_empty()
        dump.restore_backup(self.backup, NEW_DB, self.staff, dump.parse_restore(target="empty"))
        self.assertEqual(self.rows("SELECT count(*) FROM pgdas_w.logged"), [(2,)])
        entry = AuditEntry.objects.filter(action="backup.restore", ok=True).latest("pk")
        self.assertIn("existing empty database", entry.detail)

    def test_a_database_with_things_in_it_is_refused_and_left_alone(self):
        self.create_empty()
        with admin_connect(NEW_DB) as conn:
            conn.execute("CREATE TABLE mine (id int); INSERT INTO mine VALUES (1)")
        with self.assertRaisesRegex(pg.PgError, "not empty"):
            dump.restore_backup(self.backup, NEW_DB, self.staff, dump.parse_restore(target="empty"))
        self.assertEqual(self.tables(), {"public.mine"})
        self.assertEqual(self.rows("SELECT count(*) FROM mine"), [(1,)])

    def test_a_missing_database_is_not_created_when_an_existing_one_was_asked_for(self):
        with self.assertRaisesRegex(pg.PgError, "could not be opened"):
            dump.restore_backup(self.backup, NEW_DB, self.staff, dump.parse_restore(target="empty"))
        with admin_connect("postgres") as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (NEW_DB,)).fetchone())

    def test_a_new_database_name_that_exists_is_refused(self):
        with self.assertRaisesRegex(pg.PgError, "already exists"):
            dump.restore_backup(self.backup, "postgres", self.staff, dump.parse_restore())

    def test_a_choice_the_backup_cannot_meet_is_refused_before_anything_is_made(self):
        with self.assertRaisesRegex(pg.PgError, "does not hold: nope"):
            dump.restore_backup(self.backup, NEW_DB, self.staff, dump.parse_restore(schemas="nope"))
        with admin_connect("postgres") as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (NEW_DB,)).fetchone())

    def test_owners_and_privileges_can_be_kept(self):
        dump.restore_backup(self.backup, NEW_DB, self.staff, dump.parse_restore(schemas="pgdas_w", keep_owners=True))
        self.assertEqual(self.rows("SELECT count(*) FROM pgdas_w.logged"), [(2,)])

    def test_odd_names_are_refused_by_the_parser(self):
        for kwargs in ({"schemas": 'x"; DROP DATABASE postgres; --'}, {"schemas": "1abc"}, {"target": "overwrite"}):
            with self.subTest(**kwargs), self.assertRaises(pg.PgError):
                dump.parse_restore(**kwargs)
        self.assertEqual(dump.parse_restore(schemas="sales, billing sales")["schemas"], ["sales", "billing"])

    def test_the_form_passes_the_choices_on(self):
        response = self.client.post(reverse("backup_restore", args=[self.backup.pk]), {
            "new_name": NEW_DB, "confirm": dump.RESTORE_WORD, "target": "new", "only_schemas": "pgdas_w", "structure_only": "1"}, follow=True)
        self.assertContains(response, "Restored into the new database")
        self.assertEqual(self.rows("SELECT count(*) FROM pgdas_w.logged"), [(0,)])
        bad = self.client.post(reverse("backup_restore", args=[self.backup.pk]), {"new_name": "pgdas_t_other", "confirm": dump.RESTORE_WORD, "only_schemas": "x-y"}, follow=True)
        self.assertContains(bad, "Could not restore")

    def test_only_a_super_user_may_see_the_contents(self):
        other = get_user_model().objects.create_user("plain2", password="pw-12345-abc")
        client = Client()
        client.force_login(other)
        self.assertIn(client.get(reverse("backup_contents", args=[self.backup.pk])).status_code, (403, 404))
