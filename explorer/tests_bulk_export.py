"""The Export popup's endpoint: one or several tables, CSV / JSON / SQL, compression, limits and permission."""
import csv
import gzip
import io
import json
import zipfile

from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.urls import reverse
from pgdas.testing import TestCase

from audit.models import AuditEntry

from .tests import admin_connect
from .tests_admin import AdminFixture

DB, COPY = "pgdas_export_source", "pgdas_export_copy"


class BulkExportTests(AdminFixture, TestCase):
    def setUp(self):
        super().setUp()
        with admin_connect("postgres") as admin:
            for name in (DB, COPY):
                admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
                admin.execute(f"CREATE DATABASE {name}")
        with admin_connect(DB) as conn:
            conn.execute("""
                CREATE TABLE z_parent (id serial PRIMARY KEY, name text NOT NULL);
                CREATE TABLE a_child (id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, parent int REFERENCES z_parent,
                                      amount int, twice int GENERATED ALWAYS AS (amount * 2) STORED, note text);
                INSERT INTO z_parent (name) VALUES ('Ann'), ('O''Neil');
                INSERT INTO a_child (parent, amount, note) VALUES (1, -5, '=cmd'), (2, 7, NULL);
                CREATE VIEW names AS SELECT name FROM z_parent""")
        self.client = Client()
        self.client.force_login(self.staff)
        self.url = reverse("export_tables", args=[self.server.pk])

    def tearDown(self):
        with admin_connect("postgres") as admin:
            for name in (DB, COPY):
                admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        super().tearDown()

    def export(self, tables, client=None, **options):
        data = {"db": DB, "schema": "public", "table": tables, "format": "csv", "separator": "comma", "contents": "both", "compression": "none",
                "header": "1", "safe": "1", **options}
        return (client or self.client).post(self.url, data)

    def content(self, response):
        self.assertEqual(response.status_code, 200, getattr(response, "content", b""))
        return b"".join(response.streaming_content)

    def test_the_popup_is_told_the_tables_and_views(self):
        payload = self.client.get(self.url, {"db": DB, "schema": "public"}).json()
        self.assertEqual([t["name"] for t in payload["tables"]], ["a_child", "names", "z_parent"])

    def test_one_table_as_csv_with_the_chosen_options(self):
        response = self.export(["a_child"], separator="semicolon", null="NULL")
        rows = list(csv.reader(io.StringIO(self.content(response).decode()), delimiter=";"))
        self.assertIn('filename="a_child.csv"', response["Content-Disposition"])
        self.assertEqual(rows[0], ["id", "parent", "amount", "twice", "note"])
        self.assertEqual(rows[1:], [["1", "1", "-5", "-10", "'=cmd"], ["2", "2", "7", "14", "NULL"]])          # a negative number stays a number
        without = self.content(self.export(["a_child"], header="", safe="")).decode()
        self.assertTrue(without.startswith("1,1,-5,-10,=cmd"), without)

    def test_several_tables_are_a_zip_with_one_file_each(self):
        response = self.export(["a_child", "z_parent"], format="json")
        self.assertIn(f'filename="{DB}.public.zip"', response["Content-Disposition"])
        archive = zipfile.ZipFile(io.BytesIO(self.content(response)))
        self.assertEqual(archive.namelist(), ["a_child.json", "z_parent.json"])
        self.assertEqual(json.loads(archive.read("z_parent.json")), [{"id": 1, "name": "Ann"}, {"id": 2, "name": "O'Neil"}])
        self.assertEqual(AuditEntry.objects.get(action="table.export").rows, 4)

    def test_gzip_and_a_chosen_file_name(self):
        response = self.export(["z_parent"], compression="gzip", filename="../my:file")
        self.assertIn('filename="_my_file.csv.gz"', response["Content-Disposition"])
        self.assertIn("O'Neil", gzip.decompress(self.content(response)).decode())

    def test_the_sql_script_loads_into_an_empty_database(self):
        script = self.content(self.export(["a_child", "names", "z_parent"], format="sql")).decode()
        with admin_connect(COPY) as conn:
            conn.execute(script)
            self.assertEqual(conn.execute("SELECT parent, amount, twice, note FROM a_child ORDER BY id").fetchall(), [(1, -5, -10, "=cmd"), (2, 7, 14, None)])
            self.assertEqual(conn.execute("SELECT count(*) FROM names").fetchone()[0], 2)
            conn.execute("INSERT INTO z_parent (name) VALUES ('new')")                       # the counters were moved past the loaded ids
            conn.execute("INSERT INTO a_child (parent, amount) VALUES (3, 1)")
            self.assertEqual(conn.execute("SELECT max(id) FROM a_child").fetchone()[0], 3)

    def test_structure_only_and_data_only(self):
        structure = self.content(self.export(["z_parent"], format="sql", contents="structure")).decode()
        data = self.content(self.export(["z_parent"], format="sql", contents="data")).decode()
        self.assertIn("CREATE TABLE", structure)
        self.assertNotIn("INSERT INTO", structure)
        self.assertIn("INSERT INTO", data)
        self.assertNotIn("CREATE TABLE", data)

    @override_settings(MAX_EXPORT_ROWS=1)
    def test_a_table_over_the_row_limit_is_reported(self):
        response = self.export(["z_parent"])
        self.assertEqual((response["X-PGDAS-Cut"], response["X-PGDAS-Limit"]), ("z_parent", "1"))
        self.assertEqual(len(self.content(response).decode().splitlines()), 2)

    def test_bad_requests_and_people_without_export_are_refused(self):
        self.assertEqual(self.export([]).status_code, 400)
        self.assertEqual(self.export(["nope"]).status_code, 400)
        self.assertEqual(self.export(["z_parent"], format="xml").status_code, 400)
        stranger = Client()
        stranger.force_login(get_user_model().objects.create_user("pat", password="pw-12345-abc"))
        self.assertIn(self.export(["z_parent"], client=stranger).status_code, (403, 404))
        self.assertIn(stranger.get(self.url, {"db": DB, "schema": "public"}).status_code, (403, 404))
