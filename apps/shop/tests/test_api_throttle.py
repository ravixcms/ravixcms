from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from apps.shop.models import Order

from .helpers import ShopTestCase


@override_settings(RAVIX_API_RATE_LIMITS={"public": 1})
class ShopThrottleCompatibilityTests(ShopTestCase):
    def test_catalog_budget_does_not_block_checkout_or_payment_callback(self):
        self.addCleanup(cache.clear)
        self.enterContext(patch("apps.core.api_throttle.time", return_value=121))
        self.assertEqual(self.client.get(reverse("api:shop-products")).status_code, 200)
        self.assertEqual(self.client.get(reverse("api:shop-categories")).status_code, 429)

        client, checkout = self.place_order(self.client)
        self.pay(client, checkout)

        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.PAID)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 4)
