"""Alert limits per server: installation values by default, a server's own where a Super User set them."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from access_control.models import Installation, Membership, Organization, OrganizationServer
from servers.models import ServerConnection

from . import alerts
from .models import AlertThreshold


@override_settings(WATCH_BLOCKED_SECONDS=30, WATCH_IDLE_TX_SECONDS=300, WATCH_SLOW_SECONDS=300, WATCH_CONNECTIONS_PERCENT=80, WATCH_GROWTH_PERCENT=20, WATCH_GROWTH_MIN_BYTES=104857600)
class ThresholdTests(TestCase):
    def setUp(self):
        cache.clear()
        Installation.objects.update_or_create(pk=1, defaults={"completed": True})
        self.org = Organization.objects.create(name="Org")
        self.admin = get_user_model().objects.create_user("a", email="a@o.test", password="pw-12345-abc", is_staff=True)
        Membership.objects.create(user=self.admin, organization=self.org, role="super_user")
        self.server = ServerConnection.objects.create(name="Mine", host="h", username="u")
        OrganizationServer.objects.create(server=self.server, organization=self.org)
        self.client = Client()
        self.client.force_login(self.admin)

    def save(self, **fields):
        base = {"server": self.server.pk, "action": "save", **{k: "" for k in alerts.LIMITS}}
        return self.client.post(reverse("alert_thresholds"), {**base, **fields}, follow=True)

    def test_without_settings_the_installation_values_apply(self):
        self.assertEqual(alerts.limits(self.server)["slow_seconds"], 300)
        self.assertEqual(alerts.limits(self.server)["growth_min_bytes"], 104857600)

    def test_a_servers_own_values_win_and_empty_fields_fall_back(self):
        self.save(slow_seconds="60", growth_min_bytes="10")
        got = alerts.limits(self.server)
        self.assertEqual((got["slow_seconds"], got["growth_min_bytes"], got["blocked_seconds"]), (60, 10 * 1048576, 30))

    def test_reset_returns_to_the_installation_values(self):
        self.save(slow_seconds="60")
        self.client.post(reverse("alert_thresholds"), {"server": self.server.pk, "action": "reset"})
        self.assertEqual(alerts.limits(self.server)["slow_seconds"], 300)

    def test_bad_values_are_refused_and_nothing_is_saved(self):
        for field, value in (("connections_percent", "150"), ("slow_seconds", "abc"), ("growth_percent", "0")):
            page = self.save(**{field: value})
            self.assertContains(page, "must be between" if value != "abc" else "whole number")
        self.assertFalse(AlertThreshold.objects.exists())

    def test_the_limit_is_used_when_deciding_about_slow_queries(self):
        self.save(slow_seconds="60")
        seen = []
        conn = mock.MagicMock()
        conn.execute.side_effect = lambda sql, params=(): (seen.append(params), mock.MagicMock(fetchone=lambda: (0, 0) if "max_connections" not in sql else (1, 100)))[1]
        with mock.patch("watch.alerts.pg.connect") as connect:
            connect.return_value.__enter__.return_value = conn
            alerts.live(self.server)
        self.assertIn((60,), seen)

    def test_one_servers_limits_do_not_touch_another(self):
        other = ServerConnection.objects.create(name="Other", host="h", username="u")
        OrganizationServer.objects.create(server=other, organization=self.org)
        self.save(blocked_seconds="5")
        self.assertEqual(alerts.limits(other)["blocked_seconds"], 30)

    def test_only_super_users_and_only_their_own_servers(self):
        person = get_user_model().objects.create_user("p", email="p@o.test", password="pw-12345-abc")
        Membership.objects.create(user=person, organization=self.org, role="editor")
        other = Client()
        other.force_login(person)
        self.assertEqual(other.get(reverse("alert_thresholds")).status_code, 403)
        self.assertEqual(other.post(reverse("alert_thresholds"), {"server": self.server.pk, "slow_seconds": "1"}).status_code, 403)
        foreign = ServerConnection.objects.create(name="Theirs", host="h", username="u")
        OrganizationServer.objects.create(server=foreign, organization=Organization.objects.create(name="Elsewhere"))
        self.assertEqual(self.client.post(reverse("alert_thresholds"), {"server": foreign.pk, "slow_seconds": "1"}).status_code, 404)
        self.assertFalse(AlertThreshold.objects.filter(server=foreign).exists())
