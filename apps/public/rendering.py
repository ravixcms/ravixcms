"""
رندر صفحات عمومی با قالب فعال.

مسئولیت‌ها: انتخاب قالب و پیکربندی (منتشرشده یا پیش‌نویس)، ساخت زمینه‌ی مشترک (سایت، منوها، متغیرهای رنگ/فونت،
نوار مدیر)، هدرهای امنیتی و کش، و بازگشت خودکار به قالب پیش‌فرض اگر قالب فعال ناموجود یا خراب باشد.
"""
from apps.core.clilang import cli_gettext
import dataclasses
import logging
import re
from dataclasses import dataclass
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpResponse
from django.templatetags.static import static
from django.template import TemplateDoesNotExist, TemplateSyntaxError
from django.urls import reverse
from django.utils.cache import patch_vary_headers

from apps.content.models import Category, Page
from apps.core import modules
from apps.core.models import SiteSettings
from apps.media_library.models import Media
from apps.themes import engine, preview, registry, services
from apps.themes.colors import derived_palette
from apps.themes.config import localize_default_text
from apps.themes.constants import DEFAULT_THEME, FONT_SIZES, FONTS
from apps.themes.models import ThemeConfig

from apps.core.minimalhtml import unavailable_page
from .builders import category_url, language_links, localize_internal_url, page_url
from .dto import Link
from .feeds import feed_links

logger = logging.getLogger(__name__)

CSP = (
    "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "font-src 'self'; media-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
)


class ThemeUnavailable(Exception):
    """هیچ قالب معتبری (حتی پیش‌فرض) برای رندر وجود ندارد."""


@dataclass
class Resolved:
    theme: object
    doc: dict
    is_preview: bool
    fallback: bool = False


def resolve(request, *, force_draft: bool = False) -> Resolved:
    cfg = ThemeConfig.load()
    is_preview = force_draft or preview.is_active(request)
    doc = services.working_doc(cfg) if is_preview else services.published_doc(cfg)
    themes = registry.get_themes()
    theme = themes.get(doc["theme"])
    fallback = False
    if theme is None or not theme.valid:
        logger.warning(cli_gettext("The theme “%s” is not available; the default theme was used instead."), doc["theme"])
        theme, fallback = themes.get(DEFAULT_THEME), True
    if theme is None or not theme.valid:
        raise ThemeUnavailable()
    return Resolved(theme=theme, doc=doc, is_preview=is_preview, fallback=fallback)


# ------------------------------------------------------------------ اجزای زمینه
def _theme_vars(appearance: dict) -> dict:
    palette = derived_palette(appearance["primary"], appearance["background"], appearance["text"])
    font = FONTS[appearance["font"]]
    return {
        **palette,
        "font_stack": font["stack"],
        "font_size_px": FONT_SIZES[appearance["font_size"]][1],
        "font_preload_url": static(font["preload"]) if font["preload"] else "",
    }


def _media_urls(ids: list[int]) -> dict[int, str]:
    ids = [i for i in ids if i]
    if not ids:
        return {}
    return {m.pk: m.file.url for m in Media.objects.filter(pk__in=ids, kind=Media.Kind.IMAGE) if m.file}


def _build_site(request, doc: dict) -> dict:
    cfg = SiteSettings.load()
    a = doc["appearance"]
    urls = _media_urls([a["logo_media"], a["favicon_media"]])
    logo = urls.get(a["logo_media"]) or (cfg.logo.url if cfg.logo else "")
    favicon = urls.get(a["favicon_media"]) or (cfg.favicon.url if cfg.favicon else "")
    return {
        "name": cfg.localized("site_name"),
        "tagline": cfg.localized("tagline"),
        "description": cfg.localized("description"),
        "logo_url": logo,
        "favicon_url": favicon,
        "share_image_url": cfg.default_share_image.url if cfg.default_share_image else "",
        "email": cfg.admin_email,
        "phone": cfg.contact_phone,
        "address": cfg.address,
        "footer_text": cfg.localized("footer_text"),
        "home_url": reverse("public:home"),
        "search_url": reverse("public:search"),
    }


def _is_active(url: str, path: str) -> bool:
    if url == reverse("public:home") or url == "/":
        return path == url
    return path == url or path.startswith(url.rstrip("/") + "/")


def _build_menus(doc: dict, path: str) -> dict:
    from django.utils.translation import get_language

    from apps.core.regional import normalize_language

    language = normalize_language(get_language() or "")
    default_language = normalize_language(SiteSettings.load().language)
    use_translations = bool(language) and language != default_language

    def own(entry: dict) -> dict:
        """The item's title/destination for the visitor's language (empty translated values fall back to the item's own)."""
        tr = entry.get("translations", {}).get(language, {}) if use_translations else {}
        # a title written for this language is shown as written; only the item's own title may be one of the translated default texts
        label = tr.get("label") or localize_default_text(entry["label"])
        return {"label": label, "target": tr.get("target") or entry["target"], "url": tr.get("url") or entry["url"]}

    items = [(i, own(i)) for loc in doc["menus"].values() for i in loc]
    page_ids = {o["target"] for i, o in items if i["kind"] == "page"}
    cat_ids = {o["target"] for i, o in items if i["kind"] == "category"}
    pages = {p.pk: p for p in Page.objects.filter(pk__in=page_ids, status="published")} if page_ids else {}
    cats = {c.pk: c for c in Category.objects.filter(pk__in=cat_ids)} if cat_ids else {}
    result = {}
    for location, entries in doc["menus"].items():
        links = []
        for e in entries:
            kind, o = e["kind"], own(e)
            if kind == "home":
                url = reverse("public:home")
            elif kind == "blog":
                url = reverse("public:post_list")
            elif kind == "page":
                target = pages.get(o["target"])
                if target is None and o["target"] != e["target"]:  # the language's own page is gone/unpublished: use the shared one
                    target = Page.objects.filter(pk=e["target"], status="published").first()
                url = page_url(target) if target else ""
            elif kind == "category":
                target = cats.get(o["target"])
                url = category_url(target) if target else ""
            else:
                url = localize_internal_url(o["url"])
            if not url:
                continue  # هدف حذف یا منتشرنشده؛ آیتم نمایش داده نمی‌شود (پیکربندی دست‌نخورده می‌ماند)
            internal = url.startswith("/")
            links.append(Link(label=o["label"], url=url, active=internal and _is_active(url, path), new_tab=e["new_tab"]))
        result[location] = tuple(links)
    return result


def _build_viewer(request, edit_url: str = ""):
    if not preview.has_session_cookie(request):
        return None  # بازدیدکننده ناشناس: نشست را لمس نمی‌کنیم (کش عمومی و Vary سالم می‌ماند)
    user = request.user
    if not user.is_authenticated or not user.has_cap("dashboard.view"):
        return None
    return {
        "name": user.display_name,
        "panel_url": reverse("dashboard:home"),
        "edit_url": edit_url,
        "customize_url": reverse("themes:customize") if user.has_cap("themes.manage") else "",
    }


def _shop_live() -> bool:
    return bool(settings.SHOP_ENABLED and modules.is_enabled("shop"))


def _build_shop(request) -> dict:
    """``shop`` in the context of every page: whether the shop is on, the visitor's cart size and the shop's addresses.

    The cart lives in the session, so a visitor without a session cookie has 0 items and the page stays shareable by the public
    cache; with a cookie the page is already private (see ``_apply_headers``)."""
    off = {"enabled": False, "cart_count": 0, "cart_url": "", "list_url": "", "orders_url": ""}
    if not _shop_live():
        return off
    from apps.sites.middleware import current_site

    site = current_site(request)
    if site is None:
        return off
    count = 0
    if preview.has_session_cookie(request):
        from apps.shop import services

        try:
            count = sum(int(v) for v in services.cart_raw(request, site).values())
        except (TypeError, ValueError, AttributeError):
            count = 0
    return {"enabled": True, "cart_count": max(count, 0), "cart_url": reverse("shop:cart"), "list_url": reverse("shop:list"), "orders_url": reverse("shop:my_orders")}


def _build_account(request) -> dict:
    """``account`` in the context of every page: whether the visitor is signed in, their name and the sign-in / account addresses.

    Like the cart, the signed-in state is only read when the request carries a session cookie."""
    login = reverse("accounts:login") + "?" + urlencode({"next": request.path})
    state = {"authenticated": False, "name": "", "login_url": login, "register_url": reverse("accounts:register"), "account_url": "", "logout_url": ""}
    if not preview.has_session_cookie(request):
        return state
    user = request.user
    if not user.is_authenticated:
        return state
    return {**state, "authenticated": True, "name": user.display_name, "account_url": reverse("accounts:profile"), "logout_url": reverse("accounts:logout")}


def theme_has_template(theme, name: str) -> bool:
    """Does the theme ship this (optional) template? ``name`` is always one of the fixed names the core asks for."""
    path = theme.templates_dir / name
    return path.is_file() and not path.is_symlink()


def base_context(request, resolved: Resolved, *, embedded: bool = False, edit_url: str = "") -> dict:
    doc = resolved.doc
    site = _build_site(request, doc)
    header, footer = doc["header"], doc["footer"]
    cta = Link(label=header["cta_label"], url=localize_internal_url(header["cta_url"])) if header["cta_url"] else None
    return {
        "site": site,
        "theme": {"slug": resolved.theme.slug, "name": resolved.theme.display_name, "version": resolved.theme.version},
        "theme_vars": _theme_vars(doc["appearance"]),
        "header": {"show_tagline": header["show_tagline"], "sticky": header["sticky"], "show_search": header["show_search"], "cta": cta},
        "footer": {
            "text": footer["text"] or site["footer_text"],
            "show_menu": footer["show_menu"],
            "show_contact": footer["show_contact"],
            "social": tuple(Link(label=s["label"], url=s["url"], new_tab=True) for s in footer["social"]),
        },
        "menus": _build_menus(doc, request.path),
        "feeds": feed_links(request, site_name=site["name"]),
        "languages": language_links(request),
        "viewer": _build_viewer(request, edit_url),
        "shop": _build_shop(request),
        "account": _build_account(request),
        "is_preview": resolved.is_preview,
        "embedded": embedded,
    }


# ------------------------------------------------------------------ رندر نهایی
def _unavailable() -> HttpResponse:
    return HttpResponse(
        unavailable_page(),
        status=503,
        content_type="text/html; charset=utf-8",
    )


def _csp_for(request) -> str:
    """The page CSP; a page with a lite video player also allows its (privacy-friendly) player hosts as frames, nothing else."""
    hosts = sorted(h for h in (getattr(request, "csp_frame_hosts", None) or ()) if re.fullmatch(r"[a-z0-9.\-]+", h))
    return CSP + ("; frame-src 'self' " + " ".join(f"https://{h}" for h in hosts) if hosts else "")


def _apply_headers(response, request, resolved: Resolved, *, embedded: bool, status: int):
    response["Content-Security-Policy"] = _csp_for(request)
    response["X-Content-Type-Options"] = "nosniff"
    if embedded:
        response["X-Frame-Options"] = "SAMEORIGIN"
    personalised = resolved.is_preview or embedded or preview.has_session_cookie(request)
    if personalised:
        response["Cache-Control"] = "private, no-store"
    elif status == 200 and settings.PUBLIC_CACHE_SECONDS > 0:
        response["Cache-Control"] = f"public, max-age={settings.PUBLIC_CACHE_SECONDS}"
    else:
        response["Cache-Control"] = "public, max-age=0, must-revalidate"
    if personalised:
        patch_vary_headers(response, ["Cookie"])
    return response


def render_page(request, template: str, context: dict, *, status: int = 200, embedded: bool = False,
                force_draft: bool = False, edit_url: str = "", seo_factory=None, override=None) -> HttpResponse:
    """``seo_factory(site)`` دادهٔ سئو را با اطلاعات سایت می‌سازد (تا هر ویو دوباره کوئری نزند).

    ``context`` یا یک dict است یا تابعی ``(resolved, base_ctx) -> dict`` برای ویوهایی (مثل صفحه اصلی) که برای ساخت
    داده‌هایشان به قالب/پیکربندی انتخاب‌شده نیاز دارند؛ این‌طور قالب و تنظیمات فقط یک‌بار خوانده می‌شوند.

    ``override=(template_name, factory)``: an optional template the active theme may ship (the shop pages). When the theme has
    that file it is rendered with ``factory()`` as the extra context instead of ``template``/``context``; otherwise (or if
    rendering it fails) the page is rendered exactly as without ``override``.
    """
    try:
        resolved = resolve(request, force_draft=force_draft)
    except ThemeUnavailable:
        return _unavailable()
    base = base_context(request, resolved, embedded=embedded, edit_url=edit_url)
    legacy_template = template
    use_override = override is not None and theme_has_template(resolved.theme, override[0])
    if use_override:
        template, extra = override[0], override[1]()
    else:
        extra = context(resolved, base) if callable(context) else context
    ctx = {**base, **extra}
    page = ctx.get("page")
    if getattr(page, "builder", False) and getattr(page, "full_width", False) and not getattr(resolved.theme, "studio_full_width", False):
        ctx["page"] = dataclasses.replace(page, full_width=False)  # the theme did not declare a full-width layout for Studio pages
    ctx["seo"] = seo_factory(ctx["site"]) if seo_factory else {"title": ctx["site"]["name"]}
    try:
        html = engine.render(resolved.theme, template, ctx)
    except (TemplateDoesNotExist, TemplateSyntaxError):
        if use_override:  # a broken optional template must not take the page down: fall back to the core's own page
            logger.exception("The theme template “%s” of theme “%s” failed; the standard page was used instead.", template, resolved.theme.slug)
            return render_page(request, legacy_template, context, status=status, embedded=embedded, force_draft=force_draft, edit_url=edit_url, seo_factory=seo_factory)
        default = registry.get_theme(DEFAULT_THEME)
        if resolved.theme.slug == DEFAULT_THEME or default is None or not default.valid:
            raise
        logger.exception(cli_gettext("Rendering the theme “%s” failed; the default theme was used instead."), resolved.theme.slug)
        ctx["theme"] = {"slug": default.slug, "name": default.display_name, "version": default.version}
        html = engine.render(default, template, ctx)
    response = HttpResponse(html, status=status, content_type="text/html; charset=utf-8")
    return _apply_headers(response, request, resolved, embedded=embedded, status=status)
