# مستندات API (نسخهٔ v1)

پایه: `/api/v1/` — قالب JSON. احراز هویت: نشست (Session) مرورگر با CSRF؛ درخواست‌های نوشتنی باید هدر `X-CSRFToken` داشته باشند.
دسترسی‌ها بر پایهٔ «قابلیت» (capability) نقش کاربر است.

| مسیر | روش | دسترسی | شرح |
|---|---|---|---|
| `/api/v1/me/` | GET, PATCH | کاربر واردشده | پروفایل خود: `id, username, first_name, last_name, email, phone, bio, role, role_label, date_joined` (فیلدهای `id, username, role, role_label, date_joined` فقط‌خواندنی) |
| `/api/v1/users/` | GET | قابلیت `users.view` | فهرست کاربران |
| `/api/v1/site/` | GET / PATCH | GET عمومی؛ نوشتن فقط مدیر | `site_name, tagline, description, logo, favicon, contact_phone, address, footer_text, registration_open` |
| `/api/v1/dashboard/stats/` | GET | قابلیت داشبورد | آمار پنل |
| `/api/v1/system/versions/` | GET | `updates.view` | نسخهٔ هسته، قراردادها، قالب‌ها، افزونه‌ها و شمای دیتابیس (بدون مسیر/کلید) |
| `/api/v1/shop/products/` | GET | عمومی | محصولات فعال **سایتِ دامنهٔ درخواست**؛ صفحه‌بندی `?page=&page_size=` (پیش‌فرض ۲۰، حداکثر ۵۰) |
| `/api/v1/shop/orders/` | GET | قابلیت `shop.orders` + دسترسی به سایت فعال پنل | سفارش‌های سایت فعال |
| `/healthz` | GET | عمومی | `{"status":"ok"}` برای مانیتورینگ (وضعیت DB را هم می‌سنجد) |

## خطاها
`401/403` عدم دسترسی، `404` منبع نامعتبر یا متعلق به سایت دیگر (عمداً ۴۰۴ تا وجود منبع فاش نشود)، `400` اعتبارسنجی.

## نمونه
```bash
curl https://example.com/api/v1/shop/products/?page=1
curl -b cookies.txt -H "X-CSRFToken: ..." -X PATCH -d '{"first_name":"علی"}' -H 'Content-Type: application/json' https://example.com/api/v1/me/
```
افزونه‌ها می‌توانند API خود را زیر `/ext/<slug>/` ارائه کنند (نگاه کنید به `docs/plugins.md`).
> API توکنی/کلید API برای کاربران خارجی هنوز وجود ندارد (در بخش «باقی‌مانده» ذکر شده).

## محدودیت نرخ API v1

بودجه‌ها در پنجره‌های ثابت ۶۰ ثانیه‌ای، پس از احراز هویت و مجوز view، اعمال می‌شوند. HEAD در بودجه خواندن حساب می‌شود و OPTIONS سهمیه مصرف نمی‌کند. پس از مصرف بودجه، DRF پاسخ JSON معمول با وضعیت 429 و هدر Retry-After می‌دهد. مقدار هدر تعداد ثانیه‌ها تا پنجره بعدی است.

| تنظیم محیط | پیش‌فرض در دقیقه | مسیر و شناسه |
|---|---:|---|
| RAVIX_API_PUBLIC_PER_MINUTE | 180 | خواندن عمومی site و catalog فروشگاه بر اساس IP |
| RAVIX_API_PUBLIC_AUTH_PER_MINUTE | 600 | خواندن عمومی در viewهای دارای SessionAuthentication بر اساس حساب |
| RAVIX_API_ACCOUNT_PER_MINUTE | 120 | خواندن me بر اساس حساب |
| RAVIX_API_ADMIN_PER_MINUTE | 120 | کاربران، آمار، نسخه‌ها و سفارش‌های REST بر اساس حساب |
| RAVIX_API_WRITE_PER_MINUTE | 30 | نوشتن مجاز در me و site بر اساس حساب |

هر بودجه بین viewهای همان گروه مشترک است. مقدار صفر همان سیاست را غیرفعال می‌کند. خواندن عمومی بودجه بیشتری برای مرور چند منبع در هر صفحه و IPهای مشترک دارد. نوشتن حساب و تنظیمات معمولاً نتیجه اقدام دستی است و بودجه پایین‌تری دارد. مقادیر پیش‌فرض نقطه شروع‌اند و با الگوی ترافیک مشروع قابل تنظیم هستند. فهرست دسته‌ها و محصول و جزئیات محصول Shop همچنان بدون SessionAuthentication کار می‌کنند و سهمیه IP مصرف می‌کنند.

تشخیص IP از REMOTE_ADDR و RAVIX_TRUSTED_PROXIES موجود استفاده می‌کند. فقط hopهای کنترل‌شده را trusted کنید و در لبه عمومی هدرهای forwarding ورودی را بازنویسی کنید. اتصال TCP مستقیم هدرهای forwarding را برای شناسایی نادیده می‌گیرد. اگر نشانی قابل‌تشخیص نباشد، سیاست IP اعمال نمی‌شود.

کش اصلی در صورت خرابی به DatabaseCache موجود برمی‌گردد. Redis اختیاری است و Redis مشترک شمارنده اتمیک دارد. LocMem فقط در یک پردازه مشترک است. کش فایلی و DatabaseCache زیر بار هم‌زمان شمارش دقیق را تضمین نمی‌کنند. eviction، تغییر backend و restart کش حافظه‌ای ممکن است بودجه را دوباره در دسترس قرار دهند. قطع هر دو مسیر کش باعث ثبت هشدار و ادامه پاسخ تحت مجوزهای موجود می‌شود. در محیط چند worker، Redis مشترک یا کنترل تکمیلی reverse proxy را متناسب با ترافیک و توپولوژی تنظیم کنید.

مسیرهای login، recovery، پرداخت و callback، Studio، MCP، OAuth و Plugin Registry از کنترل‌های خود استفاده می‌کنند.
