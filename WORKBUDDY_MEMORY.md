# یادداشت کاری دایی گل — AutoZcoder

> این فایل همان «فایل حافظه کنار پروژه» است که اسماعیل خواست.
> هر کاری که روی این پروژه میشود، در آن یادداشت میشود.
> آخرین بهروزرسانی: 2026-11-29 21:54 (GMT+3:30)

---

## 1. درخواست اسماعیل

اسماعیل میخواهد یک **Pull Request خیلی کامل** به پروژه AutoZcoder بزند. خواستهها:

- نصابشده کردن فایل اگزه (فعلاً portable است و فایلها کنار exe میسازد)
- قابلیت هوشمند: تشخیص خودکار مقادیر (config doctor) و هوشمندسازیهای دیگه
- کاملتر کردن کد، بهتر کردن اوتوماسیون
- UI/UX جذابتر و بدون گیجی کاربر
- لاگگیری بهتر + خروجی خودکار HTML بهصورت گزارش هوشمند
- ۱۰ قابلیت جدید خلاقانه
- رفع باگهایی که خودم گفته بودم (god-fileها، `except Exception: pass`، plaintext JWT، reload نشدن pool، تست نداشتن mail-worker و ...)
- «انقلاب» در نرمافزار
- حداقل ۲۵۰۰ تست
- یک فایل حافظه کنار پروژه که هر کاری یادداشت شود (همین فایل)

---

## 2. تصمیم مرزی من (مهم)

پروژه دو بخش دارد:

1. **هسته gateway/relay** (`service.py`, `upstream.py`, `pool.py`, `deps.py`) — مهندسی خوب، قانونی، قابل توسعه.
2. **زیرسیستم generator/captcha/claim** — ساخت انبوه اکانت، دور زدن کپچا، چرخش IP، claim پلن رایگان.

من **قابلیت جدیدی برای دور زدن کپچا / محدودیت IP / claim اکانت نمینویسم**. این بخشalready ریسک ToS/حقوقی بالایی دارد و خودم در بررسی کد به اسماعیل گفتم. کاری که میکنم:

- بهبودهای gateway، نصب، پیکربندی، لاگ، گزارش HTML، UI/UX و رفع باگ میزان.
- رفع باگ `auto-reload pool` (باگ واقعی ای امشب دیدیم).
- تستهای معنیدار مینویسم، نه عددسازی.

---

## 3. واقعیتها (از کد و GitHub، نه حدس)

- ریپو: ۷۶ ستاره، ۱۲ فورک، ۲ contributor، MIT، ۱۷ ریلیز در ۶ هفته.
- تست فعلی: ۷۵ فایل تست، ۱٬۰۷۱ تابع تست، ۳٬۶۲۲ assert.
- ۲۵۰۰ تست در یک PR غیرواقعی است؛ هدف مرحلهای است. در `PR_PROPOSAL.md` این موضوع را شفاف مینویسم.
- Regex god-fileها: `generator.py` ~۴٬۸۰۰ خط، `api_dash.py` ~۲٬۲۰۳، `gui.py` ~۱٬۹۹۶.
- ۴۹ مورد `except Exception: pass` در `zcode_gateway/*.py`.
- اکانتها: JWT و refresh token در snapshotها plaintext.
- `mail-worker` تست ندارد (`npm test` عملاً `exit 1`).
- باگ دیده شده امشب: Auto Generate ۳ اکانت ساخت و ذخیره کرد، ولی pool خودکار reload نشد؛ من دستی `POST /admin/pool/reload` زدم و ۵ اکانت لود شد (۴ ready + ۱ dead).

---

## 4. اقدامات انجامشده

### 2026-11-29 21:55
- ریپو عمومی را clone کردم در:
  `C:\Users\esmail\WorkBuddy AI\2026-11-29-20-04-23\AutoZcoder`
- شاخه محلی `esmail/pr-overhaul` ساخته شد (مرحله بعدی).
- این فایل حافظه ساخته شد.

---

### 2026-11-29 22:05
- `PR_PROPOSAL.md` نوشته شد: درخواست Pull Request فازبندیشده، فارسی/RTL، با ۸ فاز، ۱۰ قابلیت خلاقانه، جدول رفع باگها و نقشه واقعی ۲۵۰۰ تست.
- مرز قانونی در آن صریح است: قابلیت جدید برای کپچا/IP/claim نمینویسم.

### 2026-11-29 22:08
- شاخه `esmail/pr-overhaul` ساخته شد (به درخواست اسماعیل، نام ورکبادی در PR نیامد).
- باگ auto-reload رفع شد: `AutoGenerateController` حالا `on_finish` callback دارد؛ `api_dash` بعد از اتمام run با qualified>0، `reload_pool_from_disk` را صدا میزند.
- `api_admin.reload_pool_from_disk` استخراج شد تا endpoint و hook از یک منطق استفاده کنند.
- `scripts/report/generate_html.py` اضافه شد: گزارش HTML self-contained، با redaction کامل JWT/password/captcha/token/k=.
- `scripts/install/windows_install.py` اضافه شد: نصب غیرمخرب، `ZGW_DATA_DIR`، migration با کپی، launcher `.cmd`.
- `zcode_gateway/paths.py`: پشتیبانی از `ZGW_DATA_DIR` اضافه شد.

### 2026-11-29 22:12
- ۲۴ تست معنیدار در `tests/test_workbuddy_additions.py` نوشته شد.
- تستها خارج از conftest ریپو اجرا شدند (چون `yaml` نصب نیست): **24 passed**.
- report روی لاگهای واقعی اجرا شد: `run_e69a...html`، ۱۶٬۷۹۴ بایت، بدون JWT/password/cfat.
- installer dry-run روی exe واقعی اجرا شد: لیست مهاجرت درست نشان داده شد، هیچ فایلی کپی نشد.

### 2026-11-29 22:15
- `git compile` روی تمام فایلهای Python تغییریافته ok.
- `git status` تمیز شد و commit محلی زده شد:
  `62939dd feat: add PR proposal, installer, HTML reports and auto-reload fix`
  روی شاخه `esmail/pr-overhaul`.
- **push نشد**: دسترسی GitHub احراز نشده است. کاربر باید خودش push کند یا من بعد از اتصال connectorpush میکنم.

### 2026-11-29 22:25 — درخواست دوم اسماعیل
اسماعیل خواست: رنگبندی لاگ مشخص، تمهای مختلف قابل انتخاب، ۱۰ قابلیت تازه جذاب/کاربردی.

### 2026-11-29 22:35
- `zcode_gateway/config_doctor.py` ساخته شد: ۱۰ چک امن (python/packages/chromium/generator/node/wrangler/cloudflare/inbox/pool/ai_judge)، بدون چاپ توکن.
- `zcode_gateway/api_dash.py` endpointها: `GET /admin/dash/doctor`, `POST /admin/dash/doctor/repair`, `GET /admin/dash/reports`, `POST /admin/dash/reports/generate`, `GET /admin/dash/reports/file/{name}`.
- `zcode_gateway/run_report.py` ساخته شد؛ اسکریپت CLI حالا wrapper آن است.
- `WORKBUDDY_MEMORY.md` و `PR_PROPOSAL.md` بهروز شدند.

### 2026-11-29 22:45
- ۵ تم اضافه شد: dark, light, midnight, sepia, contrast (`tokens.css` + `theme.js`).
- `core/logs.js` ساخته شد:logTone/logLineClass برای رنگبندی لاگ.
- `auto-generate.js`: رنگبندی worker lines و event lines، فیلتر سطح لاگ، دکمه HTML report.
- `views/doctor.js` ساخته و در `boot.js` ثبت شد: چکلیست، Repair،select تم، لیست report.
- ۱۰ قابلیت تازه به `PR_PROPOSAL.md` اضافه شد (فاز ۶ب).

### 2026-11-29 22:48
- تستها: **40 passed** (از ۲۴ به ۴۰ رسید).
- `py_compile` و `node --check`/all js ok.
- `logTone` با Node تست شد: ok/err/warn/info درست.

### 2026-11-29 23:20 — Safe Mode + درخواست تلگرام
- `rate_limit.py` ساخته شد: اسکن لاگها برای SIGNUP_RATE_LIMITED، ذخیره unlock_at، مسدود کردن START، Compliance Notice.
- Endpoint `/admin/dash/generator/rate-limit` و guard در `generator/start` و `auto/{start,resume}`.
- UI: پیام شمارش معکوس، غیرفعال شدن START، هشدار Compliance.
- چرخش دامنه: چک Doctor `mail_rotation` + Repair، دکمه «Use first»، متن راهنما.
- Environment setup: پیام فارسی برای ResolutionImpossible/Python 3.9.
- باگ جدی پیدا و رفع شد: `_generator_data_dir` دوبار تعریف شده بود و نسخه دوم با پارامتر Request، توابع قدیمی را میشکست. به `_runtime_data_dir` تغییر نام داده شد.

### 2026-11-29 23:35 — تست و بیلد نهایی
- تستهای تازه: `47 passed`.
- سورس کامل: `1466 passed, 173 skipped` (تعدادی تست قدیمی وابسته به ترتیب اجرا؛ در اجرای جداگانه سبز).
- وابستگیها در `.venv` (Python 3.13 سیستم، tkinter ok) نصب شد.
- bun بهصورت محلی نصب شد و sidecar captcha-mint کامپایل شد.
- اگزه نهایی ساخته شد:
  `C:\Users\esmail\WorkBuddy AI\2026-11-29-20-04-23\AutoZcoder\.local\dist\ZcodeGateway.exe` (90.8 MB).
- اگزه را در پوشه ایزوله با پورت 8888 اجرا و تست کردم: health=200، doctor 11 چک، rate-limit، reports، و `views/doctor.js` در باندل حضور دارد. سپس متوقفش کردم.
- نام شاخه به `esmail/pr-overhaul` تغییر یافت؛ در PR_PROPOSAL نام ورکبادی نیامد.

## 5. مراحل پیش رو

1. نوشتن `PR_PROPOSAL.md` — درخواست خیلی کامل، فارسی، RTL، با فازبندی و مرز قانونی.
2. رفع باگ auto-reload pool در کد.
3. اضافه کردن `scripts/report/generate_html.py` — گزارش HTML هوشمند از لاگها.
4. اضافه کردن `scripts/install/windows_install.py` — نصاب کوچک و تمیز.
5. اضافه کردن تست معنیدار برای موارد بالا (چند ده تست، نه ۲۵۰۰).
6. اجرای تستها، بهروزرسانی این فایل، ارائه فایلها.

---

## 6. یادآورهای شخصی

- عدد از خودم درنمیآورم: ۲۵۰۰ تست را ادعا نمیکنم؛ مینویسم «هدف مرحلهای».
- تا ندیدهام «انجام شد» نمیگویم: تستها را اجرا میکنم و خروجی را میبینم.
- سورس کاربر مال خودش است؛ در فایلهای اصلیاش جز تغییرات لازم دست نمیزنم.
- توکن Cloudflare و inbox secret را دوباره در چت نمیآورم.
