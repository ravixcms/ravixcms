from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache, caches
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.accounts.permissions import Role
from apps.accounts.tests.test_auth import make_user
from apps.core.api_throttle import ApiRateThrottle


@override_settings(RAVIX_API_RATE_LIMITS={"public": 2, "public_authenticated": 3, "account": 2, "admin": 2, "write": 1})
class ApiThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch("apps.core.api_throttle._failure_warnings", {}))
        self.enterContext(patch("apps.core.api_throttle.time", return_value=121))

    def test_public_limit_uses_trusted_identity_and_resets(self):
        url = reverse("api:site")
        # Limit the catalog request by the resolved direct client, irrespective of forwarded headers.
        with patch("apps.core.api_throttle.time", return_value=121):
            for forwarded in ("198.51.100.1", "198.51.100.2"):
                self.assertEqual(self.client.get(url, REMOTE_ADDR="192.0.2.1", HTTP_X_FORWARDED_FOR=forwarded).status_code, 200)
            blocked = self.client.get(url, REMOTE_ADDR="192.0.2.1", HTTP_X_FORWARDED_FOR="198.51.100.3")
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked.headers["Retry-After"], "59")
            self.assertEqual(set(blocked.json()), {"detail"})
            self.assertEqual(self.client.get(url, REMOTE_ADDR="192.0.2.2").status_code, 200)
        with patch("apps.core.api_throttle.time", return_value=180):
            self.assertEqual(self.client.get(url, REMOTE_ADDR="192.0.2.1").status_code, 200)

    def test_auth_and_write_budgets_are_isolated_by_account(self):
        url = reverse("api:me")
        first, second = Client(), Client()
        first.force_login(make_user("first"))
        second.force_login(make_user("second"))
        for _ in range(2):
            self.assertEqual(first.get(url).status_code, 200)
        self.assertEqual(first.get(url, REMOTE_ADDR="192.0.2.1").status_code, 429)
        self.assertEqual(second.get(url).status_code, 200)
        for client in (first, second):
            self.assertEqual(client.patch(url, {"first_name": "Changed"}, content_type="application/json").status_code, 200)
            self.assertEqual(client.patch(url, {"first_name": "Again"}, content_type="application/json").status_code, 429)

    def test_admin_budget_is_shared_across_views_after_permission_checks(self):
        self.client.force_login(make_user("plain"))
        self.assertEqual(self.client.get(reverse("api:users")).status_code, 403)
        self.client.force_login(make_user("admin", Role.ADMIN))
        self.assertEqual(self.client.get(reverse("api:users")).status_code, 200)
        self.assertEqual(self.client.get(reverse("api:dashboard-stats")).status_code, 200)
        self.assertEqual(self.client.get(reverse("api:system-versions")).status_code, 429)
        self.assertEqual(self.client.get(reverse("api:site")).status_code, 200)

    @override_settings(RAVIX_TRUSTED_PROXIES=("10.1.0.0/24",))
    def test_trusted_hops_resolve_ipv6_and_invalid_chain_does_not_merge_clients(self):
        url = reverse("api:site")
        for claimed in ("192.0.2.11", "192.0.2.12", "192.0.2.13"):
            response = self.client.get(url, REMOTE_ADDR="10.1.0.2",
                                       HTTP_X_FORWARDED_FOR=f"{claimed}, 2001:db8::1, 10.1.0.3")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(self.client.get(url, REMOTE_ADDR="10.1.0.2", HTTP_X_REAL_IP="2001:db8::2").status_code, 200)
        for _ in range(3):
            self.assertEqual(self.client.get(url, REMOTE_ADDR="10.1.0.2", HTTP_X_FORWARDED_FOR="invalid").status_code, 200)

    def test_failed_primary_uses_database_and_double_failure_is_available(self):
        url = reverse("api:site")
        database_cache = caches["throttle_fallback"]
        database_cache.clear()
        self.addCleanup(database_cache.clear)
        with patch.object(caches["default"], "add", side_effect=OSError("primary down")):
            for _ in range(2):
                self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(self.client.get(url).status_code, 429)
            with patch.object(database_cache, "add", side_effect=OSError("fallback down")):
                with self.assertLogs("apps.core.api_throttle", level="WARNING") as logs:
                    self.assertEqual(self.client.get(url).status_code, 200)
                self.assertNotIn("fallback down", " ".join(logs.output))
                self.assertIn(self.client.get(reverse("api:me")).status_code, (401, 403))

    def test_concurrent_local_cache_requests_respect_the_budget(self):
        view = SimpleNamespace(ravix_rate_scope="public", allowed_methods=["GET"])
        factory = RequestFactory()

        def check(_):
            request = factory.get("/api/v1/site/")
            request.user = SimpleNamespace(is_authenticated=False)
            return ApiRateThrottle().allow_request(request, view)

        with ThreadPoolExecutor(max_workers=4) as pool:
            decisions = list(pool.map(check, range(12)))
        self.assertEqual(sum(decisions), 2)

    def test_authenticated_public_requests_have_a_separate_budget(self):
        url = reverse("api:site")
        for _ in range(2):
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 429)
        self.client.force_login(make_user("reader"))
        for _ in range(3):
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 429)

    @override_settings(RAVIX_API_CACHE_FAILURE_POLICY="unavailable")
    def test_unavailable_policy_rejects_non_redis_without_database_fallback(self):
        with patch("apps.accounts.throttle._fallback_cache") as fallback:
            response = self.client.get(reverse("api:site"))
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("Retry-After", response)
        fallback.assert_not_called()

    @override_settings(RAVIX_API_CACHE_FAILURE_POLICY="unavailable")
    def test_unknown_ip_is_rejected_without_affecting_authenticated_requests(self):
        url = reverse("api:site")
        with patch("apps.core.api_throttle.increment_counter", return_value=1) as counter:
            self.assertEqual(self.client.get(url, REMOTE_ADDR="invalid").status_code, 503)
            counter.assert_not_called()
            self.client.force_login(make_user("known-user"))
            self.assertEqual(self.client.get(url, REMOTE_ADDR="invalid").status_code, 200)
            self.assertTrue(counter.call_args.kwargs["primary_only"])

    @override_settings(RAVIX_API_CACHE_FAILURE_POLICY="unavailable")
    def test_outage_returns_503_and_healthy_primary_retains_429_semantics(self):
        from django.core.cache.backends.redis import RedisCache

        primary = self.enterContext(patch("apps.accounts.throttle.caches"))["default"]
        primary.__class__ = RedisCache
        primary.incr.side_effect = [OSError("synthetic diagnostic"), 1, 3]
        url = reverse("api:site")
        with patch("apps.accounts.throttle._fallback_cache") as fallback:
            unavailable = self.client.get(url)
            self.assertEqual(unavailable.status_code, 503)
            self.assertNotContains(unavailable, "synthetic diagnostic", status_code=503)
            self.assertEqual(self.client.get(url).status_code, 200)
            limited = self.client.get(url)
        fallback.assert_not_called()
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited["Retry-After"], "59")
