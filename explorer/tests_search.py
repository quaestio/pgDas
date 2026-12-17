"""Search a server for a name across the databases a person may read."""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from access_control.models import DatabaseGrant, Installation, Membership, Organization, OrganizationServer
from access_control.policy import preset_permissions
from audit.models import AuditEntry

from . import search
from . import tests as shared
from .tests import admin_connect
from .tests_admin import DB
from .tests_table_script import ScriptFixture


class SearchTests(ScriptFixture):
    def setUp(self):
        super().setUp()
        with admin_connect(DB) as conn:
            conn.execute("CREATE TABLE invoices (id serial PRIMARY KEY, created_at timestamptz, total numeric(10,2));"
                         "CREATE TABLE a_b (id int); CREATE TABLE axb (id int);"
                         "CREATE VIEW paid_invoices AS SELECT id FROM invoices;"
                         "CREATE FUNCTION calc_tax(amount numeric) RETURNS numeric LANGUAGE sql AS 'SELECT amount * 0.2';"
                         "CREATE SCHEMA billing")

    def run_search(self, q, **params):
        return self.client.get(reverse("search_run", args=[self.server.pk]), {"q": q, "db": DB, **params})

    def names(self, response):
        return {(m["kind"], m["name"]) for m in response.json()["results"]}

    def test_it_finds_tables_views_columns_and_functions_by_part_of_the_name(self):
        found = self.names(self.run_search("invoice", kinds="table,view,column,function"))
        self.assertIn(("table", "invoices"), found)
        self.assertIn(("view", "paid_invoices"), found)
        self.assertIn(("function", "calc_tax"), self.names(self.run_search("CALC_TAX", kinds="function")))        # not case sensitive
        columns = [m for m in self.run_search("created", kinds="column").json()["results"] if m["parent"] == "invoices"]
        self.assertEqual((columns[0]["name"], columns[0]["detail"]), ("created_at", "timestamp with time zone"))
        self.assertIn(("schema", "billing"), self.names(self.run_search("bill", kinds="schema")))

    def test_percent_and_underscore_are_taken_literally(self):
        self.assertEqual({n for k, n in self.names(self.run_search("a_b", kinds="table"))}, {"a_b"})              # not axb
        self.assertEqual(self.names(self.run_search("%%", kinds="table")), set())

    def test_every_readable_database_is_searched_and_system_objects_are_left_out(self):
        answer = self.run_search("pg_class", db="", kinds="table,view").json()
        self.assertEqual(answer["results"], [])                                                                  # pg_catalog is not listed
        answer = self.run_search("parent_view", db="", kinds="view").json()
        self.assertEqual({m["database"] for m in answer["results"]}, {shared.TARGET["NAME"]})
        self.assertEqual(answer["searched"], answer["total"])

    def test_each_match_links_to_its_place_in_the_object_browser(self):
        by_kind = {m["kind"]: m["url"] for m in self.run_search("invoice", kinds="table,view").json()["results"]}
        self.assertIn("type=table", by_kind["table"])
        self.assertIn("table=invoices", by_kind["table"])
        self.assertIn("type=view", by_kind["view"])
        column = next(m for m in self.run_search("created_at", kinds="column").json()["results"] if m["parent"] == "invoices")
        self.assertIn("tab=columns", column["url"])
        self.assertIn(f"db={DB}", column["url"])

    def test_a_short_search_is_refused_and_the_page_opens(self):
        self.assertEqual(self.run_search("a").status_code, 400)
        page = self.client.get(reverse("search", args=[self.server.pk]))
        self.assertContains(page, 'id="searchForm"')
        self.assertContains(page, DB)
        self.assertContains(self.client.get(f"/?type=server&server={self.server.sid}"), "")                      # the browser still opens

    def test_a_search_is_written_to_the_audit_log_and_nothing_is_changed(self):
        self.run_search("invoice", kinds="table")
        entry = AuditEntry.objects.filter(action="catalog.search").latest("pk")
        self.assertIn("invoice", entry.detail)
        self.assertTrue(entry.ok)

    def test_a_database_that_fails_does_not_stop_the_others(self):
        class Down:
            def __enter__(self):
                raise OSError("down")

            def __exit__(self, *a):
                return False
        result = search.search_server(lambda name: Down(), ["one", "two"], "x", ["table"])
        self.assertEqual((result["results"], result["searched"], [d for d, _ in result["skipped"]]), ([], 0, ["one", "two"]))

    def test_a_slow_search_stops_and_says_so(self):
        times = iter([0, 0, 100, 100, 100])
        result = search.search_server(lambda name: (_ for _ in ()).throw(OSError("x")), ["a", "b", "c"], "x", ["table"], clock=lambda: next(times))
        self.assertIn("stopped after", result["stopped"])


@override_settings(SERVER_NETWORKS="any", ALLOWED_SERVER_HOSTS=[])
class EmployeeSearchTests(shared.PgFixture, TestCase):
    """An employee searches only the databases they may read."""
    OTHER = "pgdas_search_other"

    def setUp(self):
        cache.clear()
        Installation.objects.update_or_create(pk=1, defaults={"completed": True})
        org = Organization.objects.create(name="Org")
        self.server = shared.make_server()
        OrganizationServer.objects.filter(server=self.server).delete()
        OrganizationServer.objects.create(server=self.server, organization=org)
        self.db = shared.TARGET["NAME"]
        person = get_user_model().objects.create_user("e", email="e@o.test", password="pw-12345-abc")
        member = Membership.objects.create(user=person, organization=org, role="viewer")
        DatabaseGrant.objects.create(membership=member, server=self.server, database=self.db, **preset_permissions("viewer"))
        self.client = Client()
        self.client.force_login(person)
        with admin_connect("postgres") as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {self.OTHER} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {self.OTHER}")
        self.addCleanup(self.drop_other)
        with admin_connect(self.OTHER) as conn:
            conn.execute("CREATE TABLE secret_ledger (id int)")
        with admin_connect(self.db) as conn:
            conn.execute("CREATE SCHEMA IF NOT EXISTS pgdas_search; CREATE TABLE IF NOT EXISTS pgdas_search.ledger_open (id int)")
        self.addCleanup(self.drop_schema)

    def drop_other(self):
        with admin_connect("postgres") as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {self.OTHER} WITH (FORCE)")

    def drop_schema(self):
        with admin_connect(self.db) as conn:
            conn.execute("DROP SCHEMA IF EXISTS pgdas_search CASCADE")

    def test_only_the_databases_the_person_may_read_are_searched(self):
        answer = self.client.get(reverse("search_run", args=[self.server.pk]), {"q": "ledger", "kinds": "table"}).json()
        self.assertEqual({(m["database"], m["name"]) for m in answer["results"]}, {(self.db, "ledger_open")})
        self.assertEqual(answer["total"], 1)

    def test_naming_a_database_the_person_may_not_read_is_refused(self):
        response = self.client.get(reverse("search_run", args=[self.server.pk]), {"q": "ledger", "db": self.OTHER, "kinds": "table"})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("secret_ledger", response.content.decode())
