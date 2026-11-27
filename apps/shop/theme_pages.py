"""
Builds the plain data a theme gets on the shop pages it overrides (see ``apps/shop/dto.py``).

A theme overrides a shop page by shipping ``templates/shop/<page>.html``; without that file the page is the core's own
(``templates/shop/public/<page>.html`` inside the active theme's ``page_detail.html``) exactly as before. The builders below take
the same objects the core templates already use (the view's context) and turn them into frozen values: no ORM objects, forms or
sessions ever reach the theme.
"""
from urllib.parse import urlencode

from django import forms
from django.middleware.csrf import get_token
from django.template.defaultfilters import linebreaks_filter
from django.urls import reverse
from django.utils.safestring import mark_safe

from apps.core.templatetags.ravix_ui import jalali, jalali_datetime
from apps.public.dto import PageLink, Pagination

from . import money
from .dto import (ShopCartLine, ShopCartPage, ShopCategory, ShopCheckoutPage, ShopDetailPage, ShopFormField, ShopImage, ShopListPage, ShopMyOrdersPage,
                  ShopOrderEvent, ShopOrderItem, ShopOrderPage, ShopOrderSummary, ShopProduct, ShopTag, ShopTotals, ShopVariant)

# the shop pages a theme may override: <template of the core view> → <file inside the theme's templates folder>
OVERRIDABLE = ("list.html", "detail.html", "cart.html", "checkout.html", "order.html", "my_orders.html")
THEME_TEMPLATE_DIR = "shop/"

_FIELD_ATTRS = ("dir", "inputmode", "autocomplete", "rows", "maxlength")


def theme_template_name(template: str) -> str:
    return THEME_TEMPLATE_DIR + template


# ---------------------------------------------------------------- helpers
def _money(cfg, amount, code=None) -> str:
    """The same rule as the ``{% price %}`` tag: the amount in the shop currency, or in an order's own currency."""
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        return ""
    code = code or (cfg.currency if cfg else "IRT")
    if not money.is_valid(code):
        return str(amount)
    return money.format_money(amount, code, show_toman=bool(cfg and cfg.toman_display and code == cfg.currency))


def _image_url(field) -> str:
    try:
        return field.url if field else ""
    except ValueError:  # an image field without a file
        return ""


def _category_dto(c, *, depth=0, current=False, with_path=False) -> ShopCategory:
    """``path_name`` walks the parents (extra queries), so it is only filled where one category is shown, never per list row."""
    return ShopCategory(name=c.name, slug=c.slug, url=reverse("shop:list") + "?" + urlencode({"category": c.slug}), path_name=c.path_name if with_path else c.name,
                        depth=depth, current=current)


def _tag_dto(t) -> ShopTag:
    return ShopTag(name=t.name, slug=t.slug, url=reverse("shop:list") + "?" + urlencode({"tag": t.slug}))


def _variant_dto(v, cfg) -> ShopVariant:
    return ShopVariant(id=v.pk, label=v.label, sku=v.sku, price_display=_money(cfg, v.final_price), old_price_display=_money(cfg, v.price) if v.has_discount else "",
                       in_stock=v.in_stock, stock=v.stock if v.track_stock else None, low_stock=bool(v.track_stock and v.is_low_stock), image_url=_image_url(v.image))


def product_dto(p, cfg, *, full=False, variants=(), gallery=(), tags=()) -> ShopProduct:
    low, high = p.price_range
    variable = p.is_variable
    tracked = p.track_stock and not variable
    return ShopProduct(
        id=p.pk, name=p.name, slug=p.slug, url=p.get_absolute_url(), kind=p.kind, is_digital=p.is_digital, is_variable=variable,
        category=_category_dto(p.category, with_path=full) if p.category else None, sku=p.sku, image_url=_image_url(p.image),
        price=low, price_display=_money(cfg, low), price_high_display=_money(cfg, high) if variable and high != low else "", has_price_range=variable and high != low,
        old_price_display=_money(cfg, p.price) if (p.has_discount and not variable) else "", has_discount=bool(p.has_discount and not variable),
        discount_percent=p.discount_percent if (p.has_discount and not variable) else 0,
        in_stock=bool(p.in_stock), stock=p.stock if tracked else None, low_stock=bool(p.is_low_stock), weight_grams=p.weight_grams if not variable else 0,
        description=p.description if full else "", description_html=mark_safe(linebreaks_filter(p.description, autoescape=True)) if (full and p.description) else "",  # nosec B703 B308 - linebreaks_filter(autoescape=True) escapes the text first
        gallery=tuple(ShopImage(url=_image_url(g.image), alt=g.alt or p.name) for g in gallery if g.image) if full else (),
        tags=tuple(_tag_dto(t) for t in tags) if full else (), variants=tuple(_variant_dto(v, cfg) for v in variants) if full else (),
    )


def _totals(cfg, summary) -> ShopTotals:
    return ShopTotals(subtotal=summary["subtotal"], discount=summary["discount"], total=summary["total"], subtotal_display=_money(cfg, summary["subtotal"]),
                      discount_display=_money(cfg, summary["discount"]), total_display=_money(cfg, summary["total"]), has_discount=summary["discount"] > 0,
                      needs_shipping=bool(summary["needs_shipping"]))


def _cart_line_dto(l, cfg, index) -> ShopCartLine:
    p = l["product"]
    problem = ""
    if not l["ok"]:
        problem = "file" if (p.is_digital and not p.digital_file) else "stock"
    discounted = bool(l["line_discount"])
    return ShopCartLine(key=l["key"], product_name=p.name, product_url=p.get_absolute_url(), label=l["label"], sku=l["sku"] or "", is_digital=p.is_digital, qty=l["qty"],
                        unit_price_display=_money(cfg, l["unit_price"]), old_unit_price_display=_money(cfg, l["line_list_unit"]) if discounted else "",
                        line_total_display=_money(cfg, l["line_total"]), ok=bool(l["ok"]), problem=problem, stock=l["stock"], qty_field="qty_" + str(l["key"]),
                        image_url=_image_url(l["variant"].image if (l.get("variant") and l["variant"].image) else p.image))


def _form_field(bf) -> ShopFormField:
    widget = bf.field.widget
    if isinstance(widget, forms.RadioSelect):
        kind, choices = "radio", tuple((str(v), str(lbl)) for v, lbl in bf.field.choices)
    else:
        choices = ()
        if isinstance(widget, forms.Textarea):
            kind = "textarea"
        else:
            kind = {"email": "email", "tel": "tel"}.get(getattr(widget, "input_type", "text"), "text")
            if kind == "text" and widget.attrs.get("inputmode") == "tel":
                kind = "tel"
    attrs = [(k, str(widget.attrs[k])) for k in _FIELD_ATTRS if k in widget.attrs]
    if bf.field.max_length and not any(k == "maxlength" for k, _ in attrs):
        attrs.append(("maxlength", str(bf.field.max_length)))
    value = bf.value()
    return ShopFormField(name=bf.html_name, id=bf.id_for_label, label=str(bf.label), kind=kind, value="" if value is None else str(value), required=bool(bf.field.required),
                         errors=tuple(str(e) for e in bf.errors), choices=choices, attrs=tuple(attrs))


def _page_link(base_query: dict, number: int) -> str:
    query = {**base_query, **({"page": number} if number > 1 else {})}
    return reverse("shop:list") + (("?" + urlencode(query)) if query else "")


def _pagination(page, base_query: dict):
    paginator = page.paginator
    if paginator.num_pages <= 1:
        return None
    numbers = sorted({1, paginator.num_pages, *range(max(1, page.number - 2), min(paginator.num_pages, page.number + 2) + 1)})
    links, previous = [], 0
    for n in numbers:
        if previous and n - previous > 1:
            links.append(PageLink(number=0, url=""))
        links.append(PageLink(number=n, url=_page_link(base_query, n), current=n == page.number))
        previous = n
    return Pagination(page=page.number, num_pages=paginator.num_pages, total=paginator.count, has_prev=page.has_previous(), has_next=page.has_next(),
                      prev_url=_page_link(base_query, page.previous_page_number()) if page.has_previous() else "",
                      next_url=_page_link(base_query, page.next_page_number()) if page.has_next() else "", pages=tuple(links))


# ---------------------------------------------------------------- the pages
def build_list(request, ctx, title):
    cfg = ctx["shop_settings"]
    page = ctx["page"]
    base_query = {k: v for k, v in (("q", ctx["q"]), ("category", ctx["cat"]), ("kind", ctx["kind"]), ("sort", ctx["sort"]), ("tag", ctx["tag"])) if v}
    current_tag = ctx.get("current_tag")
    return ShopListPage(
        title=title, products=tuple(product_dto(p, cfg) for p in page.object_list),
        categories=tuple(_category_dto(c, depth=depth, current=c.slug == ctx["cat"]) for c, depth in ctx["categories"]),
        pagination=_pagination(page, base_query), q=ctx["q"], category=ctx["cat"], kind=ctx["kind"], sort=ctx["sort"], tag=ctx["tag"],
        current_tag=_tag_dto(current_tag) if current_tag else None, filtered=bool(base_query), total=page.paginator.count, action_url=reverse("shop:list"))


def build_detail(request, ctx, title):
    cfg = ctx["shop_settings"]
    p = ctx["p"]
    return ShopDetailPage(
        title=title, product=product_dto(p, cfg, full=True, variants=ctx["variants"], gallery=ctx["gallery"], tags=ctx["tags"]),
        related=tuple(product_dto(r, cfg) for r in ctx["related"]), add_url=reverse("shop:cart_add"), csrf_token=get_token(request),
        max_qty=p.stock if (p.track_stock and not p.is_variable) else None)


def build_cart(request, ctx, title):
    cfg = ctx["shop_settings"]
    lines = tuple(_cart_line_dto(l, cfg, i) for i, l in enumerate(ctx["lines"], 1))
    return ShopCartPage(title=title, lines=lines, totals=_totals(cfg, ctx["summary"]), update_url=reverse("shop:cart_update"), checkout_url=reverse("shop:checkout"),
                        list_url=reverse("shop:list"), csrf_token=get_token(request), empty=not lines, all_ok=all(l.ok for l in lines))


def build_checkout(request, ctx, title):
    cfg = ctx["shop_settings"]
    form = ctx["form"]
    return ShopCheckoutPage(
        title=title, lines=tuple(_cart_line_dto(l, cfg, i) for i, l in enumerate(ctx["lines"], 1)), totals=_totals(cfg, ctx["summary"]),
        fields=tuple(_form_field(bf) for bf in form), form_errors=tuple(str(e) for e in form.non_field_errors()), gateway_error=str(ctx.get("gateway_error") or ""),
        csrf_token=get_token(request), submit_url=reverse("shop:checkout"), needs_shipping=bool(ctx["summary"]["needs_shipping"]))


def build_order(request, ctx, title):
    cfg = ctx["shop_settings"]
    order = ctx["order"]
    code = order.currency
    items = tuple(
        ShopOrderItem(name=i.name, variant_label=i.variant_label, sku=i.sku, quantity=i.quantity, line_total_display=_money(cfg, i.line_total, code),
                      download_url=reverse("shop:download", args=[order.number, order.token, i.pk]) if (i.kind == "digital" and ctx["can_download"]) else "")
        for i in ctx["items"])
    summary = {"subtotal": order.subtotal, "discount": order.discount_total, "total": order.total, "needs_shipping": order.needs_shipping}
    totals = ShopTotals(subtotal=order.subtotal, discount=order.discount_total, total=order.total, subtotal_display=_money(cfg, order.subtotal, code),
                        discount_display=_money(cfg, order.discount_total, code), total_display=_money(cfg, order.total, code), has_discount=order.discount_total > 0,
                        needs_shipping=bool(summary["needs_shipping"]))
    return ShopOrderPage(
        title=title, number=order.number, status=order.status, status_label=str(order.get_status_display()), items=items, totals=totals,
        events=tuple(ShopOrderEvent(date_display=jalali_datetime(e.created_at), message=e.message or str(e.get_kind_display())) for e in ctx["events"]),
        can_pay=bool(ctx["can_pay"]), can_download=bool(ctx["can_download"]), pay_url=reverse("shop:order_pay", args=[order.number, order.token]),
        gateways=tuple((str(v), str(lbl)) for v, lbl in ctx["gateway_choices"]), csrf_token=get_token(request), created_display=jalali_datetime(order.created_at))


def build_my_orders(request, ctx, title):
    cfg = ctx["shop_settings"]
    return ShopMyOrdersPage(
        title=title, list_url=reverse("shop:list"),
        orders=tuple(ShopOrderSummary(number=o.number, url=o.get_public_url(), date_display=jalali(o.created_at), status=o.status, status_label=str(o.get_status_display()),
                                      total_display=_money(cfg, o.total, o.currency)) for o in ctx["orders"]))


BUILDERS = {"list.html": build_list, "detail.html": build_detail, "cart.html": build_cart, "checkout.html": build_checkout, "order.html": build_order,
            "my_orders.html": build_my_orders}
assert set(BUILDERS) == set(OVERRIDABLE)


def build_context(template, request, ctx, *, title, breadcrumbs) -> dict:
    """The extra context of an overriding theme template: the page's data as ``shop_page`` and the breadcrumbs."""
    return {"shop_page": BUILDERS[template](request, ctx, title), "breadcrumbs": breadcrumbs}
