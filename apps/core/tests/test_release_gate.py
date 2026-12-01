import logging

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from apps.core.logging import OrderTokenFormatter


class LanguageOriginTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="gate-user", email="gate@example.invalid", language="fa")
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.user)

    def test_requires_matching_origin_or_referer(self):
        for headers in ({}, {"HTTP_ORIGIN": "null"}, {"HTTP_ORIGIN": "https://example.invalid"}, {"HTTP_ORIGIN": "https://testserver"}):
            with self.subTest(headers=headers):
                response = self.client.post(reverse("set_language"), {"language": "en"}, **headers)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("ravix_lang", response.cookies)
        self.user.refresh_from_db()
        self.assertEqual(self.user.language, "fa")

    def test_accepts_existing_forms_and_preserves_return_path(self):
        cases = (
            ("http://testserver/fa/shop/?q=sample", {"HTTP_REFERER": "http://testserver/fa/shop/?q=sample"}),
            ("http://testserver/fa/shop/?q=sample", {"HTTP_ORIGIN": "http://testserver", "HTTP_REFERER": "http://testserver/fa/shop/?q=sample"}),
        )
        for referer, headers in cases:
            response = self.client.post(reverse("set_language"), {"language": "en"}, **headers)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"], referer.replace("/fa/", "/en/"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.language, "en")


    def test_same_origin_fetch_metadata_supports_no_referrer_order_pages(self):
        for origin, expected in (("null", 302), ("https://example.invalid", 403)):
            response = self.client.post(reverse("set_language"), {"language": "en"},
                                        HTTP_ORIGIN=origin, HTTP_SEC_FETCH_SITE="same-origin")
            self.assertEqual(response.status_code, expected)


class OrderTokenFormatterTests(SimpleTestCase):
    def test_redacts_sensitive_url_and_preserves_route(self):
        formatter = OrderTokenFormatter()
        record = logging.LogRecord("django.request", logging.WARNING, __file__, 1,
                                   "Not Found: %s", ("/fa/shop/order/RV-example/synthetic-token/download/9/",), None)
        self.assertEqual(formatter.format(record), "Not Found: /fa/shop/order/RV-example/[redacted]/download/9/")

    def test_keeps_other_messages(self):
        record = logging.LogRecord("django.request", logging.WARNING, __file__, 1, "Not Found: /shop/cart/", (), None)
        self.assertEqual(OrderTokenFormatter().format(record), "Not Found: /shop/cart/")
