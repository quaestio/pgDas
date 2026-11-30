"""A Viewer on a server saved with a superuser login cannot add, change or delete a database, table, column or row, by any route."""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from access_control.models import DatabaseGrant, Installation, Membership, Organization, OrganizationServer
from access_control.policy import preset_permissions
from explorer import tests as shared

NEW_DATABASE = "pgdas_viewer_must_not_exist"

STATEMENTS = (
    f"CREATE DATABASE {NEW_DATABASE}",
    f"DROP DATABASE {shared.TARGET['NAME']}",
    f"ALTER DATABASE {shared.TARGET['NAME']} RENAME TO {NEW_DATABASE}",
    "CREATE SCHEMA extra",
    "CREATE TABLE pgdas_v.extra (id int)",
    "DROP TABLE pgdas_v.item",
    "TRUNCATE pgdas_v.item",
    "ALTER TABLE pgdas_v.item ADD COLUMN extra int",
    "ALTER TABLE pgdas_v.item DROP COLUMN name",
    "ALTER TABLE pgdas_v.item RENAME COLUMN name TO other",
    "ALTER TABLE pgdas_v.item ALTER COLUMN name TYPE varchar(5)",
    "ALTER TABLE pgdas_v.item RENAME TO other",
    "INSERT INTO pgdas_v.item VALUES (3, 'c')",
    "UPDATE pgdas_v.item SET name = 'z' WHERE id = 1",
    "DELETE FROM pgdas_v.item WHERE id = 1",
)


@override_settings(SERVER_NETWORKS="any", ALLOWED_SERVER_HOSTS=[])
class ViewerCannotChangeAnythingTests(shared.PgFixture, TestCase):
    def setUp(self):
        cache.clear()
        Installation.objects.update_or_create(pk=1, defaults={"completed": True})
        org = Organization.objects.create(name="Org")
        self.server = shared.make_server()
        OrganizationServer.objects.filter(server=self.server).delete()
        OrganizationServer.objects.create(server=self.server, organization=org)
        self.db = shared.TARGET["NAME"]
        person = get_user_model().objects.create_user("v", email="v@o.test", password="pw-12345-abc")
        member = Membership.objects.create(user=person, organization=org, role="viewer")
        # The strongest Viewer there is: the Viewer level, and allowed to type their own SQL.
        DatabaseGrant.objects.create(membership=member, server=self.server, database=self.db, **{**preset_permissions("viewer"), "run_sql": True})
        self.client = Client()
        self.client.force_login(person)
        with shared.admin_connect(self.db) as conn:
            self.assertTrue(conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0], "the saved login must be a superuser for this test")
            conn.execute("DROP SCHEMA IF EXISTS pgdas_v CASCADE")
            conn.execute("CREATE SCHEMA pgdas_v")
            conn.execute("CREATE TABLE pgdas_v.item (id int PRIMARY KEY, name text)")
            conn.execute("INSERT INTO pgdas_v.item VALUES (1, 'a'), (2, 'b')")
        self.before = self.state()

    def state(self):
        with shared.admin_connect(self.db) as conn:
            return (conn.execute("SELECT datname FROM pg_database WHERE datname IN (%s, %s) ORDER BY 1", (self.db, NEW_DATABASE)).fetchall(),
                    conn.execute("SELECT nspname FROM pg_namespace ORDER BY 1").fetchall(),
                    conn.execute("SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema = 'pgdas_v' ORDER BY 1, ordinal_position").fetchall(),
                    conn.execute("SELECT * FROM pgdas_v.item ORDER BY id").fetchall())

    def post(self, name, body):
        return self.client.post(reverse(name, args=[self.server.pk]), body, content_type="application/json", headers={"X-Requested-With": "fetch"})

    def test_the_viewer_can_look(self):
        answer = self.post("sql_run", {"db": self.db, "sql": "SELECT * FROM pgdas_v.item"})
        self.assertEqual(answer.status_code, 200, answer.content)

    def test_every_route_refuses_every_change(self):
        for sql in STATEMENTS:
            body = {"db": self.db, "sql": sql, "confirm": "DELETE", "fingerprint": {}}
            for name in ("sql_run", "write_preview", "write_execute"):
                with self.subTest(route=name, sql=sql):
                    self.assertIn(self.post(name, body).status_code, (400, 403))
            for name in ("sql_runner", "sql_export"):
                with self.subTest(route=name, sql=sql):
                    answer = self.client.post(reverse(name, args=[self.server.pk]), {"db": self.db, "sql": sql, "format": "csv"})
                    if name == "sql_export":
                        self.assertEqual(answer.status_code, 403)
        self.assertEqual(self.state(), self.before)

    def test_the_data_grid_refuses(self):
        base = {"db": self.db, "schema": "pgdas_v", "table": "item", "edits": [], "inserts": [], "deletes": [], "confirm": "DELETE", "fingerprint": {}}
        for change in ({"inserts": [{"id": "3", "name": "c"}]}, {"edits": [{"key": {"id": "1"}, "values": {"name": "z"}}]}, {"deletes": [{"id": "1"}]}):
            for name in ("rows_preview", "rows_execute"):
                with self.subTest(route=name, change=change):
                    self.assertEqual(self.post(name, {**base, **change}).status_code, 403)
        self.assertEqual(self.state(), self.before)

    def test_maintenance_servers_and_restore_are_refused(self):
        self.assertEqual(self.post("maintenance_run", {"db": self.db, "schema": "pgdas_v", "table": "item", "operation": "vacuum"}).status_code, 403)
        for name in ("server_add", "server_create"):
            self.assertEqual(self.client.post(reverse(name)).status_code, 403, name)
        for name in ("server_update", "server_delete"):
            self.assertEqual(self.client.post(reverse(name, args=[self.server.pk])).status_code, 403, name)
        self.assertEqual(self.client.post(reverse("backup_restore", args=[1])).status_code, 403)
        self.assertEqual(self.state(), self.before)


class GridNeedsTheMatchingPermissionTests(ViewerCannotChangeAnythingTests):
    """In the data grid, adding needs insert, changing needs update and removing needs delete: having one does not give the others."""
    CHANGES = {"insert": {"inserts": [{"id": "3", "name": "c"}]}, "update": {"edits": [{"key": {"id": "1"}, "set": {"name": "z"}}]}, "delete": {"deletes": [{"key": {"id": "1"}}]}}

    def test_only_the_ticked_action_is_accepted(self):
        for ticked in self.CHANGES:
            DatabaseGrant.objects.update(insert=False, update=False, delete=False)
            DatabaseGrant.objects.update(**{ticked: True})
            for action, change in self.CHANGES.items():
                body = {"db": self.db, "schema": "pgdas_v", "table": "item", "edits": [], "inserts": [], "deletes": [], **change}
                with self.subTest(ticked=ticked, tried=action):
                    answer = self.post("rows_preview", body)                       # a preview is always rolled back
                    self.assertEqual(answer.status_code, 200 if action == ticked else 403, answer.content)
                    if action != ticked:
                        self.assertEqual(self.post("rows_execute", {**body, "confirm": "ZAP", "fingerprint": {}}).status_code, 403)
        self.assertEqual(self.state(), self.before)
    test_the_viewer_can_look = test_every_route_refuses_every_change = test_the_data_grid_refuses = test_maintenance_servers_and_restore_are_refused = None      # run once, above
