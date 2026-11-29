"""اجرای hookهای افزونه‌ها با مهار خطا. خروجی هر hook پیش از استفاده توسط هسته پاک‌سازی (sanitize) می‌شود."""
import logging

from . import events, registry, state
from .hooks_registry import HOOKS

logger = logging.getLogger("ravix.plugins")

SEO_KEYS = {"title", "description", "canonical", "robots", "og_type", "og_image"}
ROBOTS = {"index,follow", "noindex,follow", "noindex,nofollow", "index,nofollow"}
OG_TYPES = {"website", "article"}


def _iter_handlers(name):
    for slug, info in state.active_plugins().items():
        if not any(h["name"] == name for h in info.manifest.hooks):
            continue
        loaded = registry.get(slug)
        if loaded is None:
            continue
        for _prio, fn in loaded.hooks.get(name, []):
            yield loaded, fn


def sanitize_seo(original: dict, result) -> dict:
    """فقط کلیدهای مجاز و مقادیر معتبر پذیرفته می‌شود؛ هر چیز دیگر نادیده گرفته می‌شود (افزونه نمی‌تواند چیز خطرناکی در <head> بگذارد)."""
    from apps.core.safeurl import is_safe_url

    if not isinstance(result, dict):
        return original
    out = dict(original)
    for key in SEO_KEYS & set(result):
        value = result[key]
        if value is None or not isinstance(value, str):
            continue
        value = " ".join(value.split())
        if key == "title" and value:
            out[key] = value[:120]
        elif key == "description":
            out[key] = value[:320]
        elif key in ("canonical", "og_image"):
            if value == "" or (is_safe_url(value) and (value.startswith("/") or value.startswith("https://") or value.startswith("http://"))):
                out[key] = value[:500]
        elif key == "robots" and value in ROBOTS:
            out[key] = value
        elif key == "og_type" and value in OG_TYPES:
            out[key] = value
    return out


MAX_SITEMAP_ENTRIES_PER_PLUGIN = 1000


def _lastmod(value) -> str:
    import datetime

    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            return ""
    return ""


def sanitize_sitemap(original: list, result, language: str = "") -> list:
    """Extra sitemap URLs from plugins, cleaned: only paths of this language (``/<language>/…``) that are plain, safe local paths are kept;
    ``lastmod`` must be a real date; at most MAX_SITEMAP_ENTRIES_PER_PLUGIN entries are taken from one answer. Anything else is dropped."""
    from apps.core.safeurl import is_safe_url

    if not isinstance(result, (list, tuple)):
        return original
    out = list(original)
    seen = {e["path"] for e in out}
    prefix = f"/{language}/" if language else "/"
    for item in list(result)[:MAX_SITEMAP_ENTRIES_PER_PLUGIN]:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if (not isinstance(path, str) or not path.startswith(prefix) or len(path) > 500 or path.startswith("//") or "?" in path or "#" in path
                or any(c.isspace() for c in path) or not is_safe_url(path) or path in seen):
            continue
        seen.add(path)
        out.append({"path": path, "lastmod": _lastmod(item.get("lastmod")), "alternates": item.get("alternates", True) is not False})
    return out


MAX_FLOATING_ACTIONS_PER_PLUGIN = 3
MAX_FLOATING_ACTIONS = 6
_ICON_NAME = __import__("re").compile(r"^[a-z][a-z0-9_-]{0,30}$")


def sanitize_floating_actions(original: list, result, user=None) -> list:
    """Floating panel buttons from one plugin, cleaned: a short plain label, an icon *name* (never markup), a local address under the panel
    (``/panel/…``, with the script prefix when the site lives in a sub-folder), an optional capability the user must hold. At most
    MAX_FLOATING_ACTIONS_PER_PLUGIN buttons per plugin and MAX_FLOATING_ACTIONS in total are taken; anything else is dropped."""
    from django.urls import get_script_prefix

    from apps.core.safeurl import is_safe_url

    if not isinstance(result, (list, tuple)):
        return original
    out = list(original)
    panel = get_script_prefix().rstrip("/") + "/panel/"
    taken = 0
    for item in result:
        if taken >= MAX_FLOATING_ACTIONS_PER_PLUGIN or len(out) >= MAX_FLOATING_ACTIONS:
            break
        if not isinstance(item, dict):
            continue
        label, icon, url, cap = item.get("label"), item.get("icon", "circle"), item.get("url"), item.get("capability", "")
        if not isinstance(label, str) or not isinstance(url, str) or not isinstance(icon, str) or not isinstance(cap, str):
            continue
        label = " ".join(label.split())[:40]
        if (not label or not _ICON_NAME.match(icon) or len(url) > 300 or not url.startswith(panel) or url.startswith("//") or "\\" in url
                or any(c.isspace() or ord(c) < 32 for c in url) or not is_safe_url(url)):
            continue
        if cap and (user is None or not getattr(user, "has_cap", lambda c: False)(cap)):
            continue
        out.append({"label": label, "icon": icon, "url": url})
        taken += 1
    return out


COMMENT_STATUSES = {"pending", "spam"}  # افزونه فقط می‌تواند سخت‌گیرتر کند؛ تأیید خودکار ممنوع است


def sanitize_comment(original: dict, result) -> dict:
    """از خروجی hook فقط status (pending یا spam) پذیرفته می‌شود؛ افزونه نمی‌تواند متن، نویسنده یا تأییدشدن را تغییر دهد."""
    out = dict(original)
    if isinstance(result, dict) and result.get("status") in COMMENT_STATUSES:
        out["status"] = result["status"]
    return out


MAX_JSONLD_NODES = 30
MAX_JSONLD_BYTES = 60000


def sanitize_jsonld(original: list, result) -> list:
    """schema.org nodes from a plugin: a list of dicts that each have an ``@type``; ``@context`` is dropped (the core sets it); the whole answer
    must be plain JSON data and small. Anything else is ignored and the nodes stay as they were."""
    import json

    if not isinstance(result, (list, tuple)) or len(result) > MAX_JSONLD_NODES:
        return original
    out = []
    for node in result:
        if not isinstance(node, dict):
            return original
        kind = node.get("@type")
        if not (isinstance(kind, str) and kind) and not (isinstance(kind, list) and kind and all(isinstance(k, str) and k for k in kind)):
            return original
        out.append({k: v for k, v in node.items() if k != "@context" and isinstance(k, str)})
    try:
        if len(json.dumps(out, allow_nan=False)) > MAX_JSONLD_BYTES:
            return original
    except (TypeError, ValueError):
        return original
    return out


_SANITIZERS = {"public.seo": sanitize_seo, "public.jsonld": sanitize_jsonld, "comments.before_save": sanitize_comment}


def apply_filter(name, value, **ctx):
    """hookهای فیلتر را به‌ترتیب اولویت اجرا می‌کند. خطای افزونه ثبت می‌شود و مقدار قبلی حفظ می‌شود."""
    if name not in HOOKS or HOOKS[name] != "filter" or not state.active_plugins():
        return value
    from apps.core.modules import hook_allowed

    if not hook_allowed(name):  # a switched-off built-in module owns this hook
        return value
    for loaded, fn in _iter_handlers(name):
        try:
            new = fn(value, loaded.api, **ctx)
        except Exception as exc:  # noqa: BLE001
            events.record_error(loaded.slug, f"hook {name}", exc)
            continue
        if name == "public.sitemap":
            value = sanitize_sitemap(value, new, ctx.get("language", ""))
        elif name == "panel.floating_actions":
            value = sanitize_floating_actions(value, new, getattr(ctx.get("request"), "user", None))
        else:
            value = _SANITIZERS[name](value, new) if name in _SANITIZERS else new
    return value


_MISSING_ACTION_NAME = object()


def run_action(name=_MISSING_ACTION_NAME, /, **ctx):
    """Dispatch an action, accepting the legacy keyword form for its name."""
    if name is _MISSING_ACTION_NAME:
        if "name" not in ctx:
            raise TypeError("run_action() missing required argument: 'name'")
        name = ctx.pop("name")
    if name not in HOOKS or HOOKS[name] != "action" or not state.active_plugins():
        return
    from apps.core.modules import hook_allowed

    if not hook_allowed(name):
        return
    for loaded, fn in _iter_handlers(name):
        try:
            fn(loaded.api, **ctx)
        except Exception as exc:  # noqa: BLE001
            events.record_error(loaded.slug, f"hook {name}", exc)
