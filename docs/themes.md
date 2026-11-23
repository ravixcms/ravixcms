# راهنمای قالب‌ها در Ravix

این سند دو بخش دارد: **افزودن قالب جدید** (گام‌به‌گام) و **قرارداد قالب** (مرجع کامل).
برای مدیر سایت، همهٔ مدیریت قالب از پنل است: «ظاهر سایت ← قالب‌ها / سفارشی‌سازی ظاهر».
ترجمه‌پذیر کردن قالب (فایل‌های `locale/<زبان>.json`، CSS دوجهته، آدرس‌ها): [`translation.md`](translation.md).

---

## ۱. افزودن یک قالب جدید (گام‌به‌گام)

### گام ۱ – ساخت پوشهٔ قالب از روی قالب پیش‌فرض

```bash
python manage.py startheme my-theme --name "قالب من" --author "نام شما"
```

پوشهٔ `themes/my-theme/` از روی قالب `default` ساخته می‌شود (نسخهٔ `0.1.0`). نامک فقط شامل حروف کوچک
انگلیسی، عدد، `-` و `_` است. اگر دستور را نمی‌خواهید، پوشهٔ `themes/default` را دستی کپی کنید و
مقدار `slug` را در `theme.json` با نام پوشه یکی کنید.

برای نصب قالب‌ها در مسیری خارج از پروژه، آن را در `RAVIX_EXTRA_THEME_DIRS` (جداشده با ویرگول) بگذارید.

### گام ۲ – ویرایش `theme.json`

```json
{
  "api_version": 1,
  "slug": "my-theme",
  "name": {"fa": "قالب من", "en": "My theme"},   // یا یک رشتهٔ ساده؛ نگاه کنید به docs/translation.md
  "version": "0.1.0",
  "author": "نام شما",
  "description": "توضیح کوتاه (اختیاری)",
  "screenshot": "screenshot.png",
  "supports": { "home_sections": ["hero", "latest_posts", "categories", "text"] }
}
```

| فیلد | الزامی | توضیح |
|---|---|---|
| `api_version` | بله | باید `1` باشد (نسخهٔ این قرارداد). |
| `slug` | بله | دقیقاً هم‌نام پوشه. |
| `name`، `version`، `author` | بله | `version` به شکل `1.2.3`. هر بار CSS/JS را تغییر دادید، نسخه را بالا ببرید تا کش مرورگرها نو شود. |
| `description`، `screenshot` | خیر | تصویر باید داخل `static/` و png/jpg/webp باشد (پیشنهاد: ۶۴۰×۴۰۰). |
| `supports.studio_full_width` | خیر | `true` یعنی قالب چیدمان تمام‌عرض (بدون نوار کناری) برای صفحه‌های Ravix Studio دارد؛ بدون آن Studio از چیدمان معمول قالب استفاده می‌کند. |
| `supports.home_sections` | خیر | نوع بخش‌های صفحهٔ اصلی که قالب نمایش می‌دهد (پیش‌فرض: همه). |

### گام ۳ – ظاهر را بسازید

قالب‌های الزامی در `templates/` (نبودن هر کدام قالب را نامعتبر می‌کند):

| فایل | صفحه | متغیرهای اصلی |
|---|---|---|
| `base.html` | چارچوب مشترک | `site`، `theme`، `header`، `footer`، `menus` |
| `home.html` | صفحهٔ اصلی | `sections` |
| `post_list.html` | فهرست نوشته‌ها | `posts`، `pagination`، `categories`؛ و `other_languages` (فقط وقتی زبان فعلی هنوز نوشته ندارد: فهرست `LanguageOption` با `code`، `name`، `url`، `post_count` برای زبان‌هایی که نوشته دارند) |
| `post_detail.html` | یک نوشته | `post`، `related`، `comments` |
| `category_detail.html` | یک دسته‌بندی | `category`، `children`، `posts`، `pagination` |
| `tag_detail.html` | یک برچسب | `tag`، `posts`، `pagination` |
| `page_detail.html` | صفحهٔ ثابت | `page` |
| `search.html` | جستجو | `query`، `searched`، `posts`، `pages`، `pagination`، `total` |
| `404.html` | صفحهٔ پیدا نشد | — |

همهٔ صفحه‌ها `breadcrumbs` (مسیر صفحه) هم دارند. قالب‌ها فقط با `{% extends "base.html" %}` و
`{% include "partials/..." %}` به فایل‌های **همان قالب** دسترسی دارند.

### دیدگاه‌ها در `post_detail.html`

متغیر `comments` (اختیاری برای قالب؛ قالبی که آن را نمایش ندهد دیدگاهی نشان نمی‌دهد) فیلدهای `count`، `items` (درخت `CommentItem` با `author_name`، `date_display`، `date_iso`، `body_html` (پاک‌سازی‌شده)، `depth`، `reply_url`، `replies`)، `open`، `action_url`، `honeypot_name`، `notice` (`pending`/`ok`)، `errors` (`name`/`email`/`body`/`form`)، `values`، `reply_to_id`، `reply_to_name`، `cancel_reply_url`، `max_length` را دارد.
فرم باید `method="post"` به `comments.action_url` باشد و فیلد honeypot (`name="{{ comments.honeypot_name }}"`) را با CSS پنهان داشته باشد؛ توکن CSRF لازم نیست (صفحه‌های عمومی کش می‌شوند). نمونه: `themes/default/templates/partials/comments.html`. برای تودرتویی از یک partial بازگشتی استفاده کنید (`partials/comment.html`).
نام متغیرها نباید با «_» شروع شود (موتور قالب آن را رد می‌کند).

`base.html` **باید** این دو تگ را داشته باشد (برای سئوی پایه و نوار پیش‌نمایش):

```django
{% load ravix_theme %}
<head>{% theme_head %} <link rel="stylesheet" href="{% theme_static 'css/theme.css' %}"> </head>
<body>{% theme_toolbar %} ...
```

- `{% theme_head %}`: charset، viewport، عنوان، توضیحات، canonical، پیوندهای autodiscovery فید RSS/Atom (`<link rel="alternate">`، از `feeds`)، Open Graph، JSON-LD، favicon، پیش‌بارگذاری فونت
  و متغیرهای رنگ/فونت. باید اولین مورد داخل `<head>` باشد.
- `{% theme_static 'مسیر' %}`: نشانی فایل داخل `static/` همین قالب (با `?v=<version>`).
- `{% theme_toolbar %}`: نوار مدیر و هشدار حالت پیش‌نمایش؛ بلافاصله پس از `<body>`.
- فیلتر `|fa_digits`: تبدیل اعداد به ارقام فارسی.
- `{% feature_icon نام [اندازه] %}`: آیکون SVG یکی از موردهای بخش «ویژگی‌ها» (بالا).

**رنگ‌ها و فونت** را مدیر از پنل تعیین می‌کند. CSS قالب فقط از این متغیرها استفاده کند و مقدارهای پیش‌فرض را با
`:where(:root){...}` بدهد تا مقدار مدیر را نپوشاند:

`--rv-primary`، `--rv-on-primary`، `--rv-primary-soft`، `--rv-bg`، `--rv-surface`، `--rv-border`، `--rv-text`،
`--rv-muted`، `--rv-font`، `--rv-font-size`

### گام ۴ – بررسی

```bash
python manage.py check_themes my-theme
```

خطاها به فارسی گزارش می‌شوند (ساختار، فایل‌های ممنوع، تگ‌های غیرمجاز، خطای نحوی قالب).

### گام ۵ – فعال‌سازی

در پنل: «قالب‌ها» ← **پیش‌نمایش** (فقط برای شما، بدون اثر روی بازدیدکنندگان) ← **فعال‌سازی**.
قالب فعال در دیتابیس (`ThemeConfig.active_theme`) ذخیره می‌شود. «غیرفعال‌سازی» قالب فعال، قالب پیش‌فرض را برمی‌گرداند.
فهرست قالب‌ها پس از افزودن پوشهٔ جدید بدون راه‌اندازی مجدد دیده می‌شود. قالبی که از پنل آپلود شود فایل‌های استاتیکش (CSS/JS/تصویر) را از `/theme-assets/` می‌گیرد و `collectstatic` یا restart لازم نیست؛
قالبی که خودتان در `themes/` می‌گذارید باید با `python manage.py collectstatic --noinput` هنگام استقرار منتشر شود
(جزئیات در بخش «فایل‌های استاتیک قالب نصب‌شده از پنل» زیر).

---

## ۲. قرارداد قالب (مرجع)

### ساختار

```
themes/<slug>/
├── theme.json          # الزامی
├── templates/          # فقط فایل‌های .html (قالب‌های الزامی بالا + partials دلخواه)
│   └── shop/           # اختیاری: جایگزین صفحه‌های فروشگاه (بخش «صفحه‌های فروشگاه»)
├── static/             # css, js, تصویر، فونت (فایل .html ممنوع)
├── README.md           # اختیاری
└── LICENSE             # اختیاری
```

هر چیز دیگری در ریشه، قالب را نامعتبر می‌کند. قالب نامعتبر در فهرست با دلیل نشان داده می‌شود، قابل فعال‌سازی نیست و
اگر قالب فعالِ سایت بعداً خراب یا حذف شود، سایت خودکار با قالب پیش‌فرض نمایش داده می‌شود (انتخاب مدیر در دیتابیس
دست‌نخورده می‌ماند).

### امنیت: چه چیزی ممنوع است و چرا

| محدودیت | دلیل |
|---|---|
| هیچ کد پایتون از پوشهٔ قالب import یا اجرا نمی‌شود؛ نصب قالب کپی پوشه است یا (فقط با تنظیم آگاهانهٔ سرور و فقط مدیرکل) بارگذاری ZIP که قبل از نصب به‌طور کامل سنجیده می‌شود (بخش ۳) | جلوگیری از اجرای کد دلخواه روی سرور |
| فقط پسوندهای غیرقابل‌اجرا: `html css js json txt md svg png jpg jpeg gif webp ico woff woff2` | `.py`، `.sh`، `.php` و … رد می‌شوند |
| `html` فقط در `templates/` و هرگز در `static/` | فایل‌های static مستقیم از وب سرو می‌شوند |
| symlink، حجم بیش از ۵MB برای هر فایل، بیش از ۴۰۰ فایل | جلوگیری از خروج از پوشه و سوءاستفاده از منابع |
| موتور قالب جدا و قفل‌شده: فقط پوشهٔ `templates/` همان قالب، فقط `{% load ravix_theme %}`، بدون `{% debug %}`، بدون context processor | قالب به `request`، `user`، `settings`، ORM و قالب‌های پنل دسترسی ندارد |
| قالب فقط داده‌های ساده‌ی اعلام‌شده (DTO در `apps/public/dto.py`) را می‌بیند | نشت نکردن فیلدهای حساس |
| CSP: `script-src 'self'`، بدون اسکریپت درون‌خط | جلوگیری از XSS؛ جاوااسکریپت قالب باید فایل جدا در `static/` باشد |

متن نوشته‌ها هنگام ذخیره با `nh3` پاک‌سازی می‌شود، پس `{{ post.body_html }}` امن است. بقیهٔ مقادیر
خودکار escape می‌شوند.

### داده‌هایی که قالب می‌بیند

- `site`: `name`، `tagline`، `description`، `logo_url`، `favicon_url`، `email`، `phone`، `address`، `home_url`، `search_url`
- `theme`: `slug`، `name`، `version`؛ `theme_vars`: مقدارهای رنگ/فونت (برای `theme_head`)
- `header`: `show_tagline`، `sticky`، `show_search`، `cta` (`label`/`url` یا خالی)
- `footer`: `text`، `show_menu`، `show_contact`، `social` (فهرست `Link`)
- `feeds`: فهرست `FeedLink` با `title`، `url` (مطلق)، `type` (`application/rss+xml` یا `application/atom+xml`)؛ `theme_head` خودش آن‌ها را در `<head>` می‌گذارد، نیازی به کار در قالب نیست. در صفحهٔ دسته/برچسب، فید همان دسته/برچسب اول می‌آید و بعد فید کل سایت.
- `menus.header` / `menus.footer`: فهرست `Link` با `label`، `url`، `active`، `new_tab` (آیتم‌های بدون مقصد قابل‌نمایش حذف شده‌اند)؛ عنوان و نشانی همان زبان بازدیدکننده است (هر آیتم می‌تواند عنوان و مقصد جدا برای هر زبان داشته باشد)
- `viewer`: برای مدیر واردشده (`name`، `panel_url`، `edit_url`، `customize_url`) وگرنه خالی
- `post`/`posts[]`: `title`، `url`، `excerpt`، `image_url`، `author_name`، `date_display`، `date_iso`، `categories`، `tags`،
  `reading_time` و `body_html` (فقط در صفحهٔ خود نوشته)
- `page`: `title`، `url`، `body_html`، `date_display`، `date_iso`، و دو فیلد **اختیاری** مرحلهٔ چهارم (صفحه‌ساز):
  `builder` (درست یعنی `body_html` خروجی صفحه‌ساز است) و `show_title` (فقط برای صفحات صفحه‌ساز: عنوان بالای محتوا نمایش داده شود؟).
  قالب‌های قدیمی بدون تغییر کار می‌کنند (بدنه همان‌جا که بود نمایش داده می‌شود)؛ برای نمایش **تمام‌عرض** و کنترل عنوان،
  `page_detail.html` را مثل قالب پیش‌فرض (`{% if page.builder %}…{% endif %}`) به‌روز کنید. بدنهٔ صفحه‌ساز خودکفاست:
  HTML امن و یک بلوک `<style>` که فقط به کلاس‌های `bx-*` و متغیرهای `--rv-primary`/`--rv-on-primary` قالب وابسته است. جزئیات: `docs/page-builder.md`.
- `category`/`categories[]`: `name`، `slug`، `url`، `description`، `post_count`؛ `tag`: `name`، `url`
- `pagination`: `page`، `num_pages`، `total`، `has_prev`، `has_next`، `prev_url`، `next_url`، `pages[]` (`number`، `url`، `current`؛ `number=0` یعنی «…»)
- `sections[]` (صفحهٔ اصلی): `type` ∈ `hero | latest_posts | category_posts | categories | page | text | features`، به‌همراه
  `title`، `subtitle`، `body_html`، `button_label`، `button_url` و بسته به نوع `posts`، `categories`، `page` یا `items`.
  - `buttons[]`: همهٔ دکمه‌های بخش (تا ۳ دکمه؛ هرکدام `label` و `url`). `button_label`/`button_url` همان دکمهٔ نخست است (قالب‌های
    قدیمی بدون تغییر کار می‌کنند)؛ برای hero با چند دکمه `{% for b in s.buttons %}` بنویسید.
  - `body_html`: Markdown پاک‌سازی‌شده (همان فهرست تگ‌های مجاز نوشته‌ها؛ بدون اسکریپت و رویداد) برای `hero` و `text`.
  - `items[]` (فقط `features`): `title`، `icon` (نام ثابت یا خالی) و `text`. آیکون را با `{% feature_icon item.icon 28 %}` بکشید
    (SVG درون‌خطی از Ravix؛ برای نام خالی/ناشناخته چیزی برنمی‌گرداند و رنگ از `currentColor` می‌آید). نام‌ها: `FEATURE_ICONS` در `apps/themes/constants.py`.
  - متن‌ها (`title`، `subtitle`، `body_html`، متن دکمه‌ها، `items`) از قبل به **زبان فعال** درآمده‌اند: مدیر برای هر زبان در
    «سفارشی‌سازی ← صفحهٔ اصلی» متن جدا می‌دهد و زبان بدون متن به متن زبان پیش‌فرض سایت برمی‌گردد. قالب کاری برای ترجمه نمی‌کند.
  - بخش `features` فقط وقتی نشان داده می‌شود که قالب آن را در `supports.home_sections` اعلام کرده باشد.

هر فیلد جدید باید در `apps/public/dto.py` تعریف و همین‌جا مستند شود. تغییر ناسازگار در این قرارداد یعنی افزایش `api_version`.

### انتخاب زبان در قالب (`languages`)
متغیر `languages` در همهٔ صفحه‌ها برای هر ۱۰ زبان یک `LanguageLink` دارد: `code` (مثل `pt-br`، مقدار ارسالی به نمای زبان)، `hreflang` (مثل `pt-BR`)، `name` و `short_name` (نام بومی با/بدون منطقه)، `url`، `current`، `dir`.
`url` همان صفحه در زبان تازه است؛ برای نوشته، دسته و برچسب وبلاگ همان زبان است (هر نوشته یک زبان دارد) و برای برگهٔ ثابت وقتی محتوا بر پایهٔ زبان جداست صفحهٔ اصلی آن زبان.
هر گزینه را دکمهٔ یک فرم `POST` به `{% url 'set_language' %}` با فیلدهای `language` و `next` (= `url`) بسازید تا انتخاب بازدیدکننده ذخیره شود؛ بدون جاوااسکریپت هم کار می‌کند. `{% language_switcher %}` همان گزینش ساده (select) برای پاورقی است.

### وضعیت فروشگاه و حساب (`shop` و `account`)
این دو متغیر در **همهٔ** صفحه‌ها هستند (از نسخهٔ 0.11.0):

- `shop`: `enabled` (ماژول فروشگاه روشن است؟)، `cart_count` (تعداد کالاهای سبد بازدیدکننده)، `cart_url`، `list_url`، `orders_url`. وقتی فروشگاه خاموش است `enabled` نادرست و بقیه خالی یا صفر است.
- `account`: `authenticated`، `name`، `login_url` (با `next` همین صفحه)، `register_url`، و فقط برای کاربر واردشده `account_url` (نمایهٔ کاربر) و `logout_url` (باید با `POST` فراخوانی شود).

سبد و نشست فقط وقتی خوانده می‌شوند که درخواست کوکی نشست داشته باشد؛ بازدیدکنندهٔ بی‌کوکی همیشه `cart_count = 0` و `authenticated = false` می‌بیند و صفحه‌اش در کش عمومی می‌ماند (صفحهٔ بازدیدکنندهٔ دارای نشست از قبل `private` است). هرگز از این مقادیر برای تصمیم امنیتی استفاده نکنید؛ فقط برای نمایش‌اند.

### صفحه‌های فروشگاه (اختیاری؛ از 0.11.0)
اگر قالب هیچ‌کدام از فایل‌های زیر را نداشته باشد، صفحه‌های فروشگاه مثل همیشه از هسته می‌آیند (HTML فروشگاه داخل `page_detail.html` قالب). هر فایلی که قالب بگذارد جای همان صفحه را می‌گیرد:

```
templates/shop/list.html       # فهرست و جست‌وجوی محصولات
templates/shop/detail.html     # صفحهٔ محصول
templates/shop/cart.html       # سبد
templates/shop/checkout.html   # تسویه
templates/shop/order.html      # صفحهٔ سفارش (پرداخت، دانلود)
templates/shop/my_orders.html  # سفارش‌های من
```

هر یک یک **صفحهٔ کامل** است (معمولاً `{% extends "base.html" %}` و `{% block content %}`) و علاوه بر متغیرهای مشترک، دو متغیر دارد: `breadcrumbs` و `shop_page` (فیلدهای زیر؛ تعریف در `apps/shop/dto.py`). قالب به مدل‌ها، فرم‌ها، نشست و `request` دسترسی ندارد؛ پول از پیش برای زبان و ارز بازدیدکننده فرمت شده است (`*_display`) و عددهای متناظر (`price`، `total` …) فقط برای نمایش/مرتب‌سازی‌اند، نه پرداخت. قیمت نهایی همیشه سمت سرور حساب می‌شود.

اگر فایلی هنگام رندر خطا بدهد (مثلاً `extends` به فایل ناموجود)، همان صفحه با نسخهٔ هسته نمایش داده می‌شود و خطا در لاگ می‌آید.

**فرم‌ها:** هر فرم `POST` باید فیلد مخفی `csrfmiddlewaretoken` با مقدار `shop_page.csrf_token` داشته باشد (برچسب `{% csrf_token %}` در موتور قالب کار نمی‌کند). نشانی‌ها از خود DTO می‌آیند (`add_url`، `update_url`، `submit_url`، `pay_url`).

| صفحه | `shop_page` |
|---|---|
| همه | `title` |
| `list` | `products[]`، `categories[]` (با `depth` و `current`)، `pagination` (همان ساختار بالا؛ `None` وقتی یک صفحه است)، `q`، `category`، `kind`، `sort`، `tag`، `current_tag`، `filtered`، `total`، `action_url`؛ فرم فیلتر یک `GET` به `action_url` با فیلدهای `q`، `category`، `kind` (`physical`/`variable`/`digital`)، `sort` (`price_asc`/`price_desc`/`name`)، `tag` |
| `detail` | `product`، `related[]`، `add_url`، `csrf_token`، `max_qty`. فرم افزودن به سبد فیلدهای `product` (= `product.id`)، `variant` (= `variants[].id`؛ فقط محصول متغیر) و `qty` (محصول دیجیتال تعداد ندارد) را `POST` می‌کند |
| `cart` | `lines[]`، `totals`، `update_url`، `checkout_url`، `list_url`، `csrf_token`، `empty`، `all_ok`. فیلد تعداد هر خط: `lines[].qty_field` (مقدار `0` = حذف) |
| `checkout` | `lines[]`، `totals`، `fields[]`، `form_errors[]`، `gateway_error`، `csrf_token`، `submit_url`، `needs_shipping`. هر فیلد: `name`، `id`، `label`، `kind` (`text`/`email`/`tel`/`textarea`/`radio`)، `value`، `required`، `errors[]`، `choices[]` (جفت `(value, label)` برای `radio`)، `attrs[]` (جفت‌های `dir`/`inputmode`/`autocomplete`/`rows`/`maxlength`). فیلد `gateway` فقط وقتی چند درگاه فعال است می‌آید |
| `order` | `number`، `status`، `status_label`، `items[]`، `totals`، `events[]`، `can_pay`، `can_download`، `pay_url`، `gateways[]`، `csrf_token`، `created_display`. فرم پرداخت فیلد `gateway` را می‌فرستد؛ `items[].download_url` فقط برای کالای دیجیتالِ سفارش پرداخت‌شده پر است. نام، تلفن و نشانی مشتری هرگز به قالب داده نمی‌شود |
| `my_orders` | `orders[]` با `number`، `url`، `date_display`، `status`، `status_label`، `total_display` |

- `product`: `id`، `name`، `slug`، `url`، `kind`، `is_digital`، `is_variable`، `category` (`name`، `slug`، `url`، `path_name`)، `sku`، `image_url`، `price`، `price_display`، `price_high_display`، `has_price_range`، `old_price_display` و `has_discount`/`discount_percent` (برای محصول متغیر همیشه خالی)، `in_stock`، `stock` (`None` اگر موجودی کنترل نمی‌شود)، `low_stock`، `weight_grams`، و فقط در صفحهٔ محصول: `description`، `description_html` (متن escape‌شده با پاراگراف؛ بدون فیلتر چاپ شود)، `gallery[]` (`url`، `alt`)، `tags[]` (`name`، `slug`، `url`)، `variants[]` (`id`، `label`، `sku`، `price_display`، `old_price_display`، `in_stock`، `stock`، `low_stock`، `image_url`). در فهرست `gallery`، `tags` و `variants` خالی‌اند.
- `lines[]` (سبد/تسویه): `key`، `product_name`، `product_url`، `label`، `sku`، `is_digital`، `qty`، `unit_price_display`، `old_unit_price_display`، `line_total_display`، `ok`، `problem` (`stock` یا `file` یا خالی)، `stock`، `qty_field`، `image_url`.
- `totals`: `subtotal`، `discount`، `total`، `*_display`، `has_discount`، `needs_shipping`.

متن‌های رابط را با `{% trans "…" %}` و فایل‌های `locale/<زبان>.json` قالب ترجمه کنید؛ برچسب فیلدهای فرم، `status_label` و پیام‌های `events[]` از هسته و به زبان بازدیدکننده می‌آیند.

### سفارشی‌سازی توسط مدیر (بدون دست‌زدن به کد)

«سفارشی‌سازی ظاهر» چهار بخش دارد: رنگ‌ها/فونت/لوگو/آیکون، سربرگ و پانویس، منوها، بخش‌های صفحهٔ اصلی. تغییرات
**ابتدا در پیش‌نویس** ذخیره می‌شوند؛ مدیر می‌تواند در پنجرهٔ پیش‌نمایش یا با «پیش‌نمایش در سایت» نتیجه را ببیند و سپس
**منتشر کند** یا **دور بریزد**. فقط مدیرانی که قابلیت `themes.manage` دارند دسترسی دارند. رنگ‌های کم‌کنتراست
(کمتر از ۴٫۵ به ۱ طبق WCAG AA) ذخیره نمی‌شوند. این تغییرات فقط رکورد `ThemeConfig` را عوض می‌کنند و هیچ نوشته،
صفحه یا رسانه‌ای را تغییر نمی‌دهند یا حذف نمی‌کنند.

### سرعت، دسترس‌پذیری و سئو

- قالب پیش‌فرض بدون جاوااسکریپت است؛ تصاویر `loading="lazy"` دارند و فونت `font-display: swap` + preload است.
- پاسخ‌ها gzip و دارای `ETag` هستند؛ فایل‌های قالب با `?v=<version>` کش می‌شوند.
- تعداد کوئری‌های دیتابیس به تعداد نوشته‌های فهرست وابسته نیست.
- پیوند «پرش به محتوا»، ساختار عنوان‌ها (یک `h1` در هر صفحه)، `aria-current`، فوکوس مرئی، `prefers-reduced-motion`.
- `<title>`، توضیحات، canonical، Open Graph/Twitter، JSON-LD، `sitemap.xml`، `robots.txt`؛ صفحه‌های جستجو و ۴۰۴ `noindex`.

### چک‌لیست قبل از انتشار قالب

1. `python manage.py check_themes <slug>` بدون خطا.
2. در `base.html` هر دو تگ `theme_head` و `theme_toolbar` هست و رنگ‌ها فقط از `--rv-*` می‌آیند.
3. صفحهٔ اصلی با بخش‌های خالی و بدون نوشته خراب نمی‌شود (حالت خالی).
4. در موبایل (۳۶۰px) و دسکتاپ بررسی شده و با صفحه‌کلید قابل پیمایش است.
5. `version` بالا رفته و `README.md`/`LICENSE` در پوشه هست.

---

## ۳. نصب قالب از فایل ZIP (پنل)

مدیرکل می‌تواند از «قالب‌ها ← بارگذاری قالب (ZIP)» یک قالب Ravix را بارگذاری و نصب کند. **پیش‌فرض خاموش است** و فقط با تنظیم آگاهانهٔ سرور کار می‌کند.
قالب‌های وردپرس و کد PHP/پایتون پذیرفته نمی‌شوند؛ این قابلیت فقط قالب‌های Ravix (قرارداد `api_version` 1) را نصب می‌کند.

### فعال‌سازی (مدیر سرور)

```bash
sudo mkdir -p /srv/ravix/themes_installed
sudo chown ravix:ravix /srv/ravix/themes_installed && sudo chmod 750 /srv/ravix/themes_installed   # دیسک محلی
# در /etc/ravix/ravix.env :
RAVIX_THEME_INSTALL_DIR=/srv/ravix/themes_installed
RAVIX_THEME_WEB_INSTALL=true
sudo systemctl restart ravix
```

- پوشهٔ نصب جدا از کد برنامه است (کد برای سرویس فقط‌خواندنی می‌ماند) و خودکار به `RAVIX_THEME_DIRS` اضافه می‌شود. سرویس فقط در همین پوشه (و `media`) می‌نویسد.
- پوشه باید روی **دیسک محلی** باشد. قفل نصب با `flock` فایل‌سیستمی است؛ روی NFS/CIFS نصب رد می‌شود (بدون جایگزین ناامن). اگر `flock` کار نکند هم نصب انجام نمی‌شود.
- قابلیت `themes.install` فقط به مدیرکل (`SUPER_ADMIN`) داده می‌شود؛ مدیر معمولی (`themes.manage`) فقط قالب‌ها را فعال/پیش‌نمایش/سفارشی می‌کند.
- Nginx: `deploy/nginx-ravix.conf` برای مسیر `/panel/themes/upload/` سقف ۱۱MB و `limit_req` دارد. سقف واقعی را خود برنامه اعمال می‌کند (Nginx به‌تنهایی کافی نیست).
- پشتیبان‌گیری: `deploy/backup.sh` پوشهٔ `themes_installed` را هم می‌گیرد و `restore.sh` آن را برمی‌گرداند.

### ساختار ZIP

```
my-theme.zip
└── my-theme/                  ← یک پوشهٔ ریشه؛ نام آن = شناسهٔ قالب = "slug" در theme.json
    ├── theme.json
    ├── templates/             ← فقط .html؛ ۹ قالب الزامی (base، home، post_list، post_detail، category_detail، tag_detail، page_detail، search، 404)
    ├── static/                ← css، js، تصویر، فونت (فایل .html ممنوع)
    ├── README.md
    └── LICENSE
```

آماده‌سازی: همان ساختار بخش ۱ را بسازید و `python manage.py check_themes my-theme` را اجرا کنید؛ سپس پوشه را **با خود پوشه** ZIP کنید
(نه فقط محتوای آن؛ در macOS پوشهٔ `__MACOSX` را نگذارید).

### محدودیت‌ها (در سرور اعمال می‌شود)

| مورد | حد |
|---|---|
| حجم فایل ZIP | ۱۰ مگابایت |
| مجموع حجم فایل‌های بازشده | ۳۰ مگابایت (نسبت فشرده‌سازی بیش از ۱۰۰ برابر = رد) |
| تعداد فایل | ۴۰۰ (حداکثر ۸۰۰ ورودی با پوشه‌ها) |
| حجم هر فایل | ۵ مگابایت |
| طول/عمق مسیر | ۲۰۰ نویسه / ۸ سطح |
| نام فایل و پوشه | فقط حروف انگلیسی، عدد، `.`، `-`، `_`؛ بدون فاصله، فارسی و نقطهٔ ابتدایی |
| پسوندهای مجاز | html css js json txt md png jpg jpeg gif webp ico woff woff2 (و `LICENSE` بدون پسوند در ریشه) |
| **SVG** | **در نسخهٔ اول رد می‌شود** (محتوای فعال در SVG پاک‌سازی نمی‌شود؛ از png/webp/jpg استفاده کنید) |
| py، php، sh، exe و …، فایل رمزگذاری‌شده، symlink و ورودی ویژه | رد (رد امنیتی در ممیزی) |

### مراحل در پنل

1. «قالب‌ها» ← کارت «بارگذاری قالب (ZIP)» ← انتخاب فایل ← «بارگذاری و نصب».
2. سرور فهرست ZIP را بدون استخراج می‌سنجد، سپس در پوشهٔ موقتِ تصادفی استخراج می‌کند، با همان `inspect_theme_dir` (مبنای `check_themes`) اعتبارسنجی می‌کند و فقط در صورت موفقیت با `rename` اتمی نصب می‌کند.
3. قالب **خودکار فعال نمی‌شود**؛ در فهرست ظاهر می‌شود و با «پیش‌نمایش/فعال‌سازی» همان مسیر قبلی را می‌رود.
4. قالبی که از قبل وجود دارد (هر پوشه‌ای با همان نام در هر مسیر قالب) و قالب `default` **هرگز** بازنویسی نمی‌شود. برای ارتقا از به‌روزرسانی امضاشده (`docs/upgrade.md`) استفاده کنید.
5. هر درخواست در «گزارش رویدادها» (نوع «ظاهر سایت») ثبت می‌شود: آغاز، موفق، رد، رد امنیتی یا خطای داخلی (با پیشوند «نصب قالب ZIP —»). نام فایل کاربر و اطلاعات محرمانه ثبت نمی‌شود.

### خطاهای رایج

| پیام | علت و راه‌حل |
|---|---|
| نصب از طریق وب خاموش است | `RAVIX_THEME_WEB_INSTALL=true` و راه‌اندازی مجدد سرویس |
| فقط یک پوشهٔ ریشه … | فایل‌ها را داخل یک پوشه به نام شناسهٔ قالب بگذارید و دوباره ZIP کنید |
| نام «…» مجاز نیست | نام فایل/پوشه فارسی، با فاصله یا با نقطهٔ ابتدایی است |
| فایل SVG در این نسخه مجاز نیست | SVG را به png/webp تبدیل کنید |
| قالب با قرارداد سازگار نیست + فهرست خطا | همان خطاهای `check_themes`؛ اصلاح و دوباره ZIP کنید |
| قالبی با این شناسه از قبل وجود دارد | شناسه را (در theme.json و نام پوشه) تغییر دهید؛ جایگزینی انجام نمی‌شود |
| نصب دیگری در جریان است | چند ثانیه بعد دوباره تلاش کنید (قفل با پایان یا مرگ فرایند آزاد می‌شود) |
| پوشهٔ نصب قابل‌نوشتن نیست / قفل پشتیبانی نمی‌شود | مالک/مجوز `RAVIX_THEME_INSTALL_DIR` و نوع دیسک (محلی) را بررسی کنید |

### فایل‌های استاتیک قالب نصب‌شده از پنل

در تولید، فایل‌های استاتیک با `ManifestStaticFilesStorage` (نام هش‌دار + فهرست `staticfiles.json`) سرو می‌شوند و `collectstatic` هرگز از درخواست وب اجرا نمی‌شود؛ قالبی که از پنل آپلود می‌شود هم در آن فهرست نیست (روی سرور واقعی نتیجه‌اش `ValueError: Missing staticfiles manifest entry` و ۵۰۰ در `/panel/themes/` بود). برای همین دو کار شد:

- **قالب نصب‌شده از پنل** (پوشهٔ `RAVIX_THEME_INSTALL_DIR`) از مسیر جدا و بدون manifest سرو می‌شود: `/theme-assets/<slug>/<مسیر>?v=<نسخه>` (`apps/themes/assets.py`). همان لحظهٔ نصب در همهٔ workerها کار می‌کند؛ نه `collectstatic` لازم است نه restart؛ با حذف پوشهٔ قالب، ۴۰۴ می‌شود. `{% theme_static %}` و تصویر پیش‌نمایش پنل خودکار این نشانی را می‌سازند. دلیل انتخاب (به‌جای اجرای `collectstatic` از وب): نوشتن در `STATIC_ROOT` از درخواست وب به سرویس مجوز نوشتن روی استاتیک عمومی می‌دهد، با چند worker رقابت (race) و نیمه‌نوشته‌شدن manifest دارد، `STATICFILES_DIRS` فقط هنگام شروع خوانده می‌شود، و افزونه‌ای که فایل بد بنویسد روی همهٔ قالب‌ها اثر می‌گذارد. مسیر جدا فقط‌خواندنی است، اتمی (با خود قالب) است و فقط پوشهٔ `static/` همان قالب را نشان می‌دهد: بدون `..`، فایل نقطه‌دار، symlink، و بدون `.html/.svg/.xml/.php/.py`؛ با `nosniff`؛ و کش طولانی فقط وقتی `?v=` هست.
- **قالب‌های همراه پروژه** (`themes/…`) همان خط لولهٔ استاتیک و `collectstatic` هنگام استقرار را دارند.
- هر ورودی ناموجود در manifest دیگر ۵۰۰ نمی‌دهد: `apps.core.staticstorage.RavixStaticFilesStorage` نشانی ساده (بدون هش) می‌دهد و یک هشدار لاگ می‌کند (فایل گم‌شده فقط ۴۰۴ می‌شود).
- قالب نصب‌شده از پنل عمداً در `STATICFILES_DIRS` نیست؛ `collectstatic` آن را نمی‌بیند و لازم هم نیست.

**نامک تکراری.** اگر قالبی با همان `slug` هم در پروژه (`themes/<slug>`) و هم در پوشهٔ نصب پنل باشد (مثلاً Nova ۱.۰ که قبلاً آپلود شده و حالا Nova همراه پروژه است)، **پوشهٔ مقدم‌تر در `RAVIX_THEME_DIRS` برنده است** (ترتیب: `themes/`، پوشه‌های اضافه، پوشهٔ نصب پنل)؛ نسخهٔ آپلودی نادیده گرفته می‌شود، در لاگ هشدار می‌آید، پنل پیام «در دو پوشه وجود دارد» می‌دهد و `ravix_preflight` پوشهٔ بی‌استفاده را نام می‌برد. آپلود دوبارهٔ همان نامک از پنل رد می‌شود. پاک‌سازی (پنل حذف قالب ندارد):
```bash
sudo rm -rf /srv/ravix/themes_installed/nova     # فقط نسخهٔ بی‌استفادهٔ آپلودی؛ themes/nova دست نمی‌خورد
sudo -u ravix /srv/ravix/venv/bin/python manage.py ravix_preflight   # هشدار «بی‌استفاده» باید رفته باشد
```
پس از حذف، صفحهٔ قالب‌ها خودکار تازه می‌شود (مهر `.revision`) و restart لازم نیست. اگر `staticfiles/themes/nova` از `collectstatic` دستی قبلی هست، `collectstatic --noinput` همان را با نسخهٔ پروژه جایگزین می‌کند.

### نکات امنیتی برای توسعه‌دهندگان قالب

- قالب‌ها با موتور قفل‌شده رندر می‌شوند (فقط `{% load ravix_theme %}`)؛ کدی اجرا نمی‌شود. فایل پایتون/PHP هرگز پذیرفته نمی‌شود.
- جاوااسکریپت فقط فایل جدا در `static/` باشد (CSP: `script-src 'self'`).
- فایل‌های قالب مستقیم از وب سرو می‌شوند؛ چیز محرمانه (کلید، رمز) در قالب نگذارید.
- فقط قالب‌های منبع مورد اعتماد را نصب کنید؛ تگ‌های داخلی Django مثل `{% url %}` در موتور قالب باز هستند.
