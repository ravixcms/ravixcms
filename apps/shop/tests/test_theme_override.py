"""A theme can override the shop pages (templates/shop/<page>.html) and every page gets ``shop`` and ``account`` state.

The theme used here is generic (a copy of the default theme plus the optional shop templates); nothing in it is specific to one site.
"""
import re
from unittest import mock

from django.test import Client, RequestFactory

from apps.public import rendering
from apps.themes import services
from apps.themes.tests.helpers import ThemeDirMixin

from . import helpers
from ..models import Order

PAGE = '{% extends "base.html" %}{% block content %}<main id="shop-override" data-page="@NAME@">' "@BODY@" "</main>{% endblock %}"  # no str.format: the template syntax is full of braces

TEMPLATES = {
    "list.html": ("list", '{% for p in shop_page.products %}<b class="p">{{ p.name }}|{{ p.price }}|{{ p.kind }}|{{ p.url }}</b>{% endfor %}'
                  '|total={{ shop_page.total }}|cart={{ shop.cart_count }}|auth={{ account.authenticated }}|login={{ account.login_url }}'),
    "detail.html": ("detail", '<h1>{{ shop_page.product.name }}</h1>|{{ shop_page.product.price_display }}|{{ shop_page.add_url }}'
                    '|<input type="hidden" name="csrfmiddlewaretoken" value="{{ shop_page.csrf_token }}">|{{ shop_page.product.description_html }}'),
    "cart.html": ("cart", '|empty={{ shop_page.empty }}|{% for l in shop_page.lines %}<i class="l">{{ l.product_name }}|{{ l.qty }}|{{ l.qty_field }}|{{ l.ok }}</i>{% endfor %}'
                  '|total={{ shop_page.totals.total }}|{{ shop_page.update_url }}'),
    "checkout.html": ("checkout", '{% for f in shop_page.fields %}<f class="f">{{ f.name }}:{{ f.kind }}:{{ f.required }}</f>{% endfor %}|error={{ shop_page.gateway_error }}'
                      '|total={{ shop_page.totals.total }}'),
    "order.html": ("order", '|no={{ shop_page.number }}|status={{ shop_page.status }}|pay={{ shop_page.can_pay }}|{{ shop_page.pay_url }}'
                   '{% for i in shop_page.items %}<i class="i">{{ i.name }}|{{ i.quantity }}</i>{% endfor %}'),
    "my_orders.html": ("my_orders", '{% for o in shop_page.orders %}<o class="o">{{ o.number }}|{{ o.status }}</o>{% endfor %}'),
}


def write_shop_templates(path, only=None, content=None):
    folder = path / "templates" / "shop"
    folder.mkdir(parents=True, exist_ok=True)
    for filename, (name, body) in TEMPLATES.items():
        if only and filename not in only:
            continue
        (folder / filename).write_text(content or PAGE.replace("@NAME@", name).replace("@BODY@", body), encoding="utf-8")


class OverrideBase(ThemeDirMixin, helpers.ShopTestCase):
    def activate(self, slug="mkt", **kw):
        self.install_theme(slug, edit=lambda p: write_shop_templates(p, **kw))
        services.activate(mock.Mock(user=self.superadmin, META={}), slug)


class CoreFallbackTests(OverrideBase):
    def test_theme_without_override_keeps_the_core_pages(self):
        r = self.client.get("/fa/shop/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('class="shop-filters"', html)  # the core's own list page
        self.assertNotIn("shop-override", html)

    def test_only_the_pages_a_theme_ships_are_overridden(self):
        self.activate(only={"list.html"})
        self.assertIn('id="shop-override"', self.client.get("/fa/shop/").content.decode())
        detail = self.client.get("/fa/shop/p/book/").content.decode()
        self.assertNotIn("shop-override", detail)
        self.assertIn('class="detail"', detail)  # the detail page is still the core's

    def test_a_template_that_fails_to_render_falls_back_to_the_core_page(self):
        self.activate(only={"list.html"}, content='{% extends "no-such-template.html" %}')
        r = self.client.get("/fa/shop/")
        self.assertEqual(r.status_code, 200)
        self.assertIn('class="shop-filters"', r.content.decode())

    def test_pages_without_a_builder_are_never_overridden(self):
        # sandbox / gateway redirect pages keep the core templates even when the theme ships overrides
        self.activate()
        _c, r = self.place_order()
        self.assertEqual(r.status_code, 302)  # the sandbox redirect, not a theme page


class OverridePagesTests(OverrideBase):
    def setUp(self):
        super().setUp()
        self.activate()

    def test_list_gets_plain_products(self):
        r = self.client.get("/fa/shop/")
        html = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertIn('data-page="list"', html)
        self.assertNotIn('class="shop-filters"', html)
        self.assertIn("کتاب آزمایشی|150000|physical|/fa/shop/p/book/", html)
        self.assertIn("total=1", html)
        self.assertEqual(r["Cache-Control"], "private, no-store")

    def test_list_filters_and_search_still_work(self):
        html = self.client.get("/fa/shop/?q=zzz-nothing").content.decode()
        self.assertIn("total=0", html)
        self.assertNotIn('class="p"', html)

    def test_detail(self):
        html = self.client.get("/fa/shop/p/book/").content.decode()
        self.assertIn("<h1>کتاب آزمایشی</h1>", html)
        self.assertIn("/fa/shop/cart/add/", html)
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', html)
        self.assertTrue(token and len(token.group(1)) >= 32)
        self.assertIn("<p>توضیح</p>", html)  # description_html is escaped paragraphs

    def test_detail_description_is_escaped(self):
        self.product.description = "<script>alert(1)</script>"
        self.product.save()
        html = self.client.get("/fa/shop/p/book/").content.decode()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_cart_empty_and_filled(self):
        self.assertIn("empty=True", self.client.get("/fa/shop/cart/").content.decode())
        c = Client()
        self.add_to_cart(c, qty=2)
        html = c.get("/fa/shop/cart/").content.decode()
        self.assertIn("empty=False", html)
        self.assertIn(f"کتاب آزمایشی|2|qty_{self.product.pk}|True", html)
        self.assertIn("total=300000", html)
        self.assertIn("/fa/shop/cart/update/", html)

    def test_cart_update_through_the_overridden_form_names(self):
        c = Client()
        self.add_to_cart(c)
        c.post("/fa/shop/cart/update/", {f"qty_{self.product.pk}": "3"})
        self.assertIn("total=450000", c.get("/fa/shop/cart/").content.decode())

    def test_checkout_fields(self):
        c = Client()
        self.add_to_cart(c)
        html = c.get("/fa/shop/checkout/").content.decode()
        for name, kind in (("customer_name", "text"), ("phone", "tel"), ("email", "email"), ("address", "textarea"), ("note", "text")):
            self.assertIn(f"{name}:{kind}:", html)
        self.assertIn("total=150000", html)

    def test_checkout_validation_error_still_returns_400_with_the_page(self):
        c = Client()
        self.add_to_cart(c)
        r = c.post("/fa/shop/checkout/", {"customer_name": "x"})
        self.assertEqual(r.status_code, 400)
        self.assertIn('data-page="checkout"', r.content.decode())

    def test_order_page_and_no_secret_leak(self):
        c, r = self.place_order()
        _ref, page = self.pay(c, r)
        order = Order.objects.get()
        html = page.content.decode()
        self.assertIn(f"no={order.number}", html)
        self.assertIn("status=paid", html)
        self.assertNotIn("09123456789", html)  # the customer's phone / address never reach the theme
        self.assertNotIn("تهران", html)

    def test_my_orders_needs_login_then_lists_orders(self):
        self.assertEqual(Client().get("/fa/shop/my-orders/").status_code, 302)
        c = Client()
        c.force_login(self.admin)
        self.add_to_cart(c)
        c.post("/fa/shop/checkout/", self.checkout_data())
        html = c.get("/fa/shop/my-orders/").content.decode()
        self.assertIn('data-page="my_orders"', html)
        self.assertEqual(len(re.findall(r'class="o"', html)), 1)


class SharedStateTests(OverrideBase):
    """``shop`` and ``account`` exist on every page; they never expose per-visitor data to a visitor without a session."""

    def setUp(self):
        super().setUp()
        self.activate()

    def test_anonymous_without_cookie(self):
        html = Client().get("/fa/shop/").content.decode()
        self.assertIn("cart=0", html)
        self.assertIn("auth=False", html)
        self.assertRegex(html, r"login=/[^|<]*login/\?next=")

    def test_cart_count_follows_the_session(self):
        c = Client()
        self.add_to_cart(c, qty=3)
        self.assertIn("cart=3", c.get("/fa/shop/").content.decode())

    def test_signed_in_state(self):
        c = Client()
        c.force_login(self.admin)
        self.assertIn("auth=True", c.get("/fa/shop/").content.decode())

    def test_state_on_a_normal_page_of_the_site(self):
        # the home page is rendered by the same context builder
        r = self.client.get("/fa/")
        self.assertEqual(r.status_code, 200)

    def test_unit_state_builders(self):
        rf = RequestFactory()
        request = rf.get("/fa/blog/")
        account = rendering._build_account(request)
        self.assertFalse(account["authenticated"])
        self.assertEqual(account["account_url"], "")
        self.assertIn("next=%2Ffa%2Fblog%2F", account["login_url"])
        with mock.patch.object(rendering, "_shop_live", return_value=False):
            self.assertEqual(rendering._build_shop(request), {"enabled": False, "cart_count": 0, "cart_url": "", "list_url": "", "orders_url": ""})
