"""Importing a .sql file: all or nothing, check first, Super Users only, and no psql commands."""
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase
from django.urls import reverse
from pgdas.testing import TestCase

from audit.models import AuditEntry

from . import sql_import
from .pg import PgError
from .tests import admin_connect
from .tests_admin import AdminFixture

DB = "pgdas_sql_import"
DUMP = b"""--
-- PostgreSQL database dump
--
\\restrict abc123
SET search_path = public;
CREATE TABLE t (id int PRIMARY KEY, note text);
CREATE FUNCTION f() RETURNS int LANGUAGE sql AS $$ SELECT 1; $$;
COPY public.t (id, note) FROM stdin;
1\ta;b
2\t\\N
\\.
INSERT INTO t VALUES (3, '50% done; ok');
\\unrestrict abc123
"""


class ParseTests(SimpleTestCase):
    def test_statements_copy_rows_and_dollar_quotes(self):
        found = sql_import.parse(DUMP)
        self.assertEqual(len(found), 5)
        self.assertEqual(found[3][1], "1\ta;b\n2\t\\N\n")

    def test_nothing_is_left_out_silently(self):
        self.assertEqual(len(sql_import.parse(b"SELECT 1; SELECT 2")), 2)                 # the last one needs no semicolon
        with self.assertRaises(PgError):
            sql_import.parse(b"SELECT 1;\nSELECT 2 garbage garbage")

    def test_psql_commands_and_transaction_control_are_refused(self):
        for text in (b"\\! echo hi\n", b"SELECT 1;\n\\! whoami\n", b"\\connect other\nSELECT 1;", b"BEGIN;\nSELECT 1;\nCOMMIT;", b"-- only a comment\n",
                     b"COPY t FROM stdin;\n1\n"):
            with self.subTest(text=text), self.assertRaises(PgError):
                sql_import.parse(text)


class ImportTests(AdminFixture, TestCase):
    def setUp(self):
        super().setUp()
        with admin_connect("postgres") as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
            admin.execute(f"CREATE DATABASE {DB}")
        self.client = Client()
        self.client.force_login(self.staff)

    def tearDown(self):
        with admin_connect("postgres") as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        super().tearDown()

    def send(self, data=DUMP, step="import", client=None, name="x.sql", **extra):
        return (client or self.client).post(reverse("import_sql", args=[self.server.pk]),
                                            {"db": DB, "step": step, "file": SimpleUploadedFile(name, data), **extra})

    def tables(self):
        with admin_connect(DB) as conn:
            return conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1").fetchall()

    def test_check_changes_nothing_and_import_loads_everything(self):
        answer = self.send(step="check")
        self.assertEqual(answer.status_code, 200, answer.content)
        self.assertEqual(self.tables(), [])
        self.assertEqual(self.send().json()["imported"], True)
        with admin_connect(DB) as conn:
            self.assertEqual(conn.execute("SELECT id, note FROM t ORDER BY id").fetchall(), [(1, "a;b"), (2, None), (3, "50% done; ok")])
        self.assertTrue(AuditEntry.objects.filter(action="sql.import", ok=True).exists())

    def test_one_failing_statement_imports_nothing(self):
        answer = self.send(b"CREATE TABLE one (id int);\nSELECT * FROM missing;")
        self.assertEqual(answer.status_code, 400)
        self.assertIn("Statement 2 failed", answer.json()["error"])
        self.assertEqual(self.tables(), [])

    def test_removing_things_needs_the_word_and_other_files_are_refused(self):
        script = b"CREATE TABLE one (id int);\nDROP TABLE one;"
        self.assertEqual(self.send(script).status_code, 400)
        self.assertEqual(self.send(script, confirm="IMPORT").status_code, 200)
        self.assertEqual(self.send(name="x.txt").status_code, 400)

    def test_the_sql_runner_runs_a_script_and_records_its_text(self):
        page = self.client.get(reverse("sql_runner", args=[self.server.pk]), {"db": DB})
        self.assertContains(page, "data-sql-script")
        script = b"CREATE TABLE one (id int);\nCREATE ROLE nobody_here PASSWORD 'hunter2';\nDROP ROLE nobody_here;"
        answer = self.send(script, name="script.sql", source="runner", confirm="IMPORT")
        self.assertEqual(answer.status_code, 200, answer.content)
        detail = AuditEntry.objects.get(action="sql.import", ok=True).detail
        self.assertIn("CREATE TABLE one", detail)
        self.assertNotIn("hunter2", detail)

    def test_only_super_users(self):
        other = Client()
        other.force_login(get_user_model().objects.create_user("pat", password="pw-12345-abc"))
        self.assertIn(self.send(client=other).status_code, (403, 404))
        self.assertEqual(self.tables(), [])

    def test_an_empty_database_offers_the_sql_runner_and_the_import(self):
        html = self.client.get(reverse("detail"), {"type": "tables", "server": self.server.pk, "db": DB, "schema": "public"}).content.decode()
        self.assertIn("data-sql-import", html)
        self.assertIn(">SQL runner</a>", html)
