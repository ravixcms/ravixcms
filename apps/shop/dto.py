"""
Plain data the shop pages hand to a theme that overrides them (``templates/shop/<page>.html``).

Like ``apps/public/dto.py`` this is a security boundary: a theme never receives ORM objects, forms, the session or the
request, only the frozen values below. Money is already formatted for the visitor's language and currency (``*_display``);
the matching integers are the shop-currency amounts in the smallest unit the shop stores (never use them for payment).
Every field added here must be documented in ``docs/themes.md`` (shop page overrides).
"""
from dataclasses import dataclass, field
from typing import Optional

from apps.public.dto import Pagination


@dataclass(frozen=True)
class ShopCategory:
    name: str
    slug: str
    url: str
    path_name: str = ""  # "Parent / Child"
    depth: int = 0  # 0 for a top-level category (only filled in the category filter list)
    current: bool = False


@dataclass(frozen=True)
class ShopTag:
    name: str
    slug: str
    url: str


@dataclass(frozen=True)
class ShopImage:
    url: str
    alt: str = ""


@dataclass(frozen=True)
class ShopVariant:
    id: int
    label: str
    sku: str
    price_display: str
    old_price_display: str  # "" when the variant has no discount
    in_stock: bool
    stock: Optional[int] = None  # None when the stock is not tracked
    low_stock: bool = False
    image_url: str = ""


@dataclass(frozen=True)
class ShopProduct:
    """One product. In the product list ``gallery``, ``variants`` and ``tags`` are empty (they are filled on the product page)."""
    id: int
    name: str
    slug: str
    url: str
    kind: str  # "physical" | "digital" | "variable"
    is_digital: bool
    is_variable: bool
    category: Optional[ShopCategory]
    sku: str
    image_url: str
    price: int  # the lowest price a visitor pays (variable product: the cheapest variant)
    price_display: str
    price_high_display: str  # variable product with different variant prices: the highest one; else ""
    has_price_range: bool
    old_price_display: str  # price before the discount; "" when there is no discount (never for a variable product)
    has_discount: bool
    discount_percent: int
    in_stock: bool
    stock: Optional[int]  # None when the stock is not tracked
    low_stock: bool
    weight_grams: int = 0
    description: str = ""  # plain text
    description_html: str = ""  # the text escaped and broken into paragraphs: safe to print with no filter
    gallery: tuple = field(default_factory=tuple)  # of ShopImage
    tags: tuple = field(default_factory=tuple)  # of ShopTag
    variants: tuple = field(default_factory=tuple)  # of ShopVariant (variable products)


@dataclass(frozen=True)
class ShopCartLine:
    key: str
    product_name: str
    product_url: str
    label: str  # the variant label, or ""
    sku: str
    is_digital: bool
    qty: int
    unit_price_display: str
    old_unit_price_display: str  # "" when there is no discount
    line_total_display: str
    ok: bool  # false: not enough stock, or a digital file that is not ready
    problem: str = ""  # "" | "stock" | "file" (when ok is false)
    stock: int = 0
    qty_field: str = ""  # the name of the quantity input in the cart form (qty_<key>)
    image_url: str = ""


@dataclass(frozen=True)
class ShopTotals:
    subtotal: int
    discount: int
    total: int
    subtotal_display: str
    discount_display: str
    total_display: str
    has_discount: bool
    needs_shipping: bool


@dataclass(frozen=True)
class ShopFormField:
    name: str
    id: str
    label: str
    kind: str  # "text" | "email" | "tel" | "textarea" | "radio"
    value: str = ""
    required: bool = False
    errors: tuple = field(default_factory=tuple)  # of str
    choices: tuple = field(default_factory=tuple)  # of (value, label) for kind "radio"
    attrs: tuple = field(default_factory=tuple)  # of (name, value): dir / inputmode / autocomplete / rows / maxlength


@dataclass(frozen=True)
class ShopOrderItem:
    name: str
    variant_label: str
    sku: str
    quantity: int
    line_total_display: str
    download_url: str = ""  # only for a digital item of a paid order


@dataclass(frozen=True)
class ShopOrderEvent:
    date_display: str
    message: str


@dataclass(frozen=True)
class ShopOrderSummary:
    number: str
    url: str
    date_display: str
    status: str
    status_label: str
    total_display: str


# ---------------------------------------------------------------- one object per page (the ``shop_page`` variable)
@dataclass(frozen=True)
class ShopListPage:
    title: str
    products: tuple  # of ShopProduct
    categories: tuple  # of ShopCategory (depth-first, with ``depth``)
    pagination: Optional[Pagination]
    q: str = ""
    category: str = ""  # the selected category slug
    kind: str = ""
    sort: str = ""
    tag: str = ""
    current_tag: Optional[ShopTag] = None
    filtered: bool = False
    total: int = 0
    action_url: str = ""  # the address of the list (the filter form's GET target)
    kinds: tuple = ("physical", "variable", "digital")
    sorts: tuple = ("price_asc", "price_desc", "name")


@dataclass(frozen=True)
class ShopDetailPage:
    title: str
    product: ShopProduct
    related: tuple  # of ShopProduct
    add_url: str  # POST target of the add-to-cart form
    csrf_token: str  # the value of the hidden csrfmiddlewaretoken input of every POST form on the page
    max_qty: Optional[int] = None  # None: no limit besides the cart's own


@dataclass(frozen=True)
class ShopCartPage:
    title: str
    lines: tuple  # of ShopCartLine
    totals: ShopTotals
    update_url: str
    checkout_url: str
    list_url: str
    csrf_token: str
    empty: bool = False
    all_ok: bool = True


@dataclass(frozen=True)
class ShopCheckoutPage:
    title: str
    lines: tuple  # of ShopCartLine
    totals: ShopTotals
    fields: tuple  # of ShopFormField (customer name, phone, email, address when shipping is needed, notes, gateway when several)
    form_errors: tuple  # of str (errors that belong to no field)
    gateway_error: str  # a message that blocks ordering (gateway off, too many attempts, out of stock …); "" when none
    csrf_token: str
    submit_url: str = ""
    needs_shipping: bool = True


@dataclass(frozen=True)
class ShopOrderPage:
    title: str
    number: str
    status: str  # pending_payment | paid | processing | shipped | completed | cancelled | refunded
    status_label: str
    items: tuple  # of ShopOrderItem
    totals: ShopTotals
    events: tuple  # of ShopOrderEvent
    can_pay: bool  # pending payment: show the pay form
    can_download: bool
    pay_url: str
    gateways: tuple  # of (value, label); more than one means the visitor must choose
    csrf_token: str
    created_display: str = ""


@dataclass(frozen=True)
class ShopMyOrdersPage:
    title: str
    orders: tuple  # of ShopOrderSummary
    list_url: str = ""
