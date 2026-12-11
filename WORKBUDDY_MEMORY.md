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

### 2026-11-29 23:58 — redesign داشبورد
- صفحه **Overview** به‌عنوان خانه پیش‌فرض: hero با ring سلامت، KPIها، Quick actions، چک‌لیست Doctor، گزارش‌ها، endpoints قابل کپی، Safe Mode.
- سیستم طراحی: hero gradient در `.main`، سایدبار/تاپ‌بار tinted، برند gradient، دکمه‌های 32px با hover lift و spinner busy، فوکوس ring، nav active gradient.
- لاگین جدید: reveal کلید، دکمه «Unlock dashboard» با busy state، favicon.
- CSS تازه برای Overview با breakpointهای 980/1040/900/520.
- QA با Edge headless روی ۴ صفحه Overview/Accounts/Analytics/Settings؛ ۲ اصلاح: گرید ۵+۱ → ۳ ستون، KPI پول خالی هم‌رنگ خنثی شد.
- باگ واقعی پیدا شد: `httpx.InvalidURL: Invalid port: ':1]'` چون NO_PROXY سیستم `[::1]` دارد و httpx هر آیتم را URL می‌خواند. `normalize_no_proxy()` در `process_env.py` اضافه و در `create_app`/`gui_main.main`/`main` صدا زده شد. تست: health=200 در ۱ ثانیه.

### 2026-11-30 00:10 — نصاب ویندوز (Inno Setup)
- Inno Setup 7.1.1 x64 از ریلیز رسمی GitHub دانلود و **portable** در `.local/tools/InnoSetup` باز شد (بدون نصب سیستم). نکته: مسیر setup نباید فاصله داشته باشد و در Git Bash باید از PowerShell برای پاس‌دادن سوییچ‌ها استفاده کرد، وگرنه `/SWITCH` به مسیر تبدیل می‌شود.
- `scripts/installer/make_wizard_images.py`: ساخت BMPهای 164×314 و 55×55 از برند (Pillow در venv).
- `scripts/installer/zcode-gateway.iss`: AppId ثابت `982950A2-06F2-4F6A-B440-B34F9DEEB7D4`، نصب پیش‌فرض Program Files + گزینه per-user، AppMutex هم‌نام برنامه، Start Menu/دسکتاپ، autostart اختیاری، `installed.flag` در [Code]، حذف داده انجام نمی‌شود.
- `scripts/installer/build_installer.ps1`: نسخه از پکیج، اجرای `windows.ps1`، پیدا کردن ISCC از `.local/tools` یا PATH، رجیستری wizard images، خروجی `ZcodeGateway-Setup-<version>.exe`.
- `paths.py`: اگر `installed.flag` کنار exe باشد، داده در `%LOCALAPPDATA%/ZcodeGateway` می‌ماند؛ portable دست‌نخورده. تست اضافه شد.
- تست‌ها: **54 passed** در `test_workbuddy_additions.py` (شامل ۴ تست NO_PROXY و ۲ تست installed.flag).
- بیلد exe با داشبورد جدید در حال اجراست؛ بعد: کامپایل Setup و تست نصب/اجرا/حذف بی‌صدا.

### 2026-11-30 00:25 — نصاب نهایی و تست دودی
- exe نهایی با داشبورد جدید: **97.8 MB** (`.local/dist/ZcodeGateway.exe`).
- Setup نهایی: **`.local/dist/ZcodeGateway-Setup-3.0.0.exe`** (99.1 MB) — Inno Setup 7.1.1.
- نصب بی‌صدا `/VERYSILENT /CURRENTUSER /DIR=C:\Users\esmail\ZcodeGatewayQA3`: exit=0، فایل‌ها و `installed.flag` سرجا؛ uninstall: exit=0 و پوشه کامل حذف شد.
- اجرای نسخه نصبی: `/health`=200، `/dash/`=200، متن راهنمای جدید لاگین داخل باندل، `overview.js`=200 (20.5KB). سپس بسته شد.
- اسکرین‌شات ویزارد: `.local/qa-installer-welcome.png` — پنل برند سمت چپ، عنوان Welcome، دکمه‌های استاندارد.
- تست کامل سورس: **1524 passed, 173 skipped** در 253s.
- نکته تست: نصب در ریشه `C:\` به‌خاطر نبود دسترسی نوشتن با exit=1 شکست می‌خورد؛ مسیر تست باید زیر پروفایل کاربر باشد. همچنین PyInstaller یک child process جدا دارد؛ برای حذف کامل باید هر دو پروسه بسته شوند، وگرنه uninstaller فایل exe را باقی می‌گذارد (رفتار طبیعی ویندوز).
- Welcome page با `DisableWelcomePage=no` فعال شد تا برند دیده شود.
- تغییری در کد اپ لازم نبود؛ فقط [Files] حالا `installed.flag` را نصب می‌کند تا uninstaller آن را هم پاک کند.

### 2026-11-30 00:35 — commit و وضعیت push
- commit 1: `6929e5a feat: redesign dashboard with overview page and fix NO_PROXY crash` (۱۴ فایل، +1158/−49).
- commit 2: `6cb45c0 feat: add Inno Setup installer and build pipeline` (۹ فایل، +390/−10).
- push با حساب `Esmail-sarhadi` رد شد: `Permission to B3hnamR/AutoZcoder.git denied` (403). راه‌حل در بخش «مراحل پیش رو».
- فایل‌های خروجی: `.local/dist/ZcodeGateway.exe` (97.8MB)، `.local/dist/ZcodeGateway-Setup-3.0.0.exe` (99.1MB).
- `.local/tools/InnoSetup` نسخه portable ابزار بیلد است (در git نیست).

---

### 2026-11-30 00:55 — PR #7 ساخته شد
- توکن GitHub داده‌شده مال حساب `Esmail-sarhadi` بود که `permissions.push=false` روی `B3hnamR/AutoZcoder` دارد؛ push مستقیم همچنان 403.
- fork با API ساخته شد و branch به fork push شد. خطای `GH007` (ایمیل خصوصی) با بازنویسی تاریخچه ۶ commit به noreply (`45729949+Esmail-sarhadi@users.noreply.github.com`) رفع شد؛ بکاپ محلی: `backup/esmail-pr-overhaul-preemail`.
- PR: **https://github.com/B3hnamR/AutoZcoder/pull/7** — ۶ commit، ۳۷ فایل، base `master`، state open.
- **یادآوری امنیتی:** توکن در چت آمده؛ باید در GitHub باطل/چرخش شود.

---

### 2026-11-30 01:10 — اسکرین‌شات‌های نهایی + فیکس Config Doctor
- اسکرین‌شات‌های داشبورد با Playwright از سورس و با داده دموی `.local/dist`: `.local/qa3-overview.png`، `qa3-accounts.png`، `qa3-analytics.png`، `qa3-doctor.png`، `qa3-settings.png`، `qa3-overview-light.png`، `qa3-mobile.png` (تم تیره/روشن/موبایل). اسکرین‌شات صفحه Welcome نصاب: `.local/qa-installer-welcome.png`.
- حین QA معلوم شد صفحه Config Doctor با خطای SyntaxError («Unexpected reserved word») کلاً بالا نمی‌آمد: `await refresh()` داخل تابع غیر-async `mount` در `views/doctor.js`.
- فیکس: فراخوانی `refresh()` بدون await؛ دو تست Playwright اضافه شد: `test_every_dashboard_view_module_parses` (import همه ویوها) و `test_config_doctor_mounts_checks`. جمع تست‌های افزوده: ۵۶.
- exe و Setup با فیکس بازسازی شدند: `ZcodeGateway.exe` (102.5MB، 00:30) و `ZcodeGateway-Setup-3.0.0.exe` (99.1MB).
- تأیید exe جدید: صفحه Doctor با ۱۱ کارت و بدون خطای کنسول؛ نصب سایلنت per-user exit=0، اجرای نسخه نصب‌شده و سرو فایل اصلاح‌شده، آنینستال exit=0 و حذف کامل پوشه/شورتکات.

---

### 2026-11-30 01:25 — رفع فلش‌زدن پنجره‌های cmd
- علت اصلی: صفحه Overview هر ۱۰ ثانیه `/admin/dash/doctor` را دوباره صدا می‌زد و Config Doctor هر بار ۴-۵ پروسه (python/node) را بدون `CREATE_NO_WINDOW` اجرا می‌کرد → پشت‌سرهم cmd فلش می‌زد. sidecar کپچا و `claim_start` هم فلگ مخفی نداشتند.
- فیکس: هِلپر `_hidden()` در `config_doctor.py` و `captcha_tickets.py`؛ فلگ مخفی در sidecar `generator/claim_start.py`؛ کش `lastDoctor` در `overview.js` (doctor فقط در لود اول، Run health check و بعد از Repair دوباره اجرا می‌شود).
- تست‌ها: ۲ یونیت ویندوزی برای فلگ‌ها + ۱ تست Playwright برای poll نشدن doctor؛ ۳۳ تست داشبورد و ۵۶ تست افزوده‌ها سبز.
- exe/Setup با این تغییر بازسازی شدند (exe 00:54، Setup 00:55). تست exe: در ۱۱.۵ ثانیه فقط ۱ درخواست doctor، کلیک Run health check یکی اضافه کرد؛ صفحه Doctor ۱۱ کارت؛ نسخه نصب‌شده هم asset جدید را سرو کرد و آنینستال تمیز بود.
- نکته: در تست اول، یک exe قدیمی جامانده (orphan) پورت 8788 را گرفته بود و نتیجه را گمراه کرد؛ kill شد. یک تغییر uncommitted در `zcode_gateway/api_dash.py` (ساعت 00:54) دیده شد که کار من نیست و دست‌نخورده ماند.

---

## 5. وضعیت تحویل

- PR #7 ساخته شد (از fork `Esmail-sarhadi`) و منتظر review/merge اسماعیل است.
- خروجی‌های بیلد در `.local/dist/` هستند و در git نیستند: `ZcodeGateway.exe` (102.5MB) و `ZcodeGateway-Setup-3.0.0.exe` (99.1MB) — بازسازی‌شده با فیکس Config Doctor در 2026-11-30 00:30.
- اسکرین‌شات‌های ارائه: `.local/qa3-*.png` و `.local/qa-installer-welcome.png`.
- توکن GitHub که در چت آمد باید باطل/چرخش شود.
- اگر اسماعیل تو را collaborator کند، می‌توانی مستقیم روی خود ریپو کار کنی؛ الان branch روی fork است.

---

## 6. یادآورهای شخصی

- عدد از خودم درنمیآورم: ۲۵۰۰ تست را ادعا نمیکنم؛ مینویسم «هدف مرحلهای».
- تا ندیدهام «انجام شد» نمیگویم: تستها را اجرا میکنم و خروجی را میبینم.
- سورس کاربر مال خودش است؛ در فایلهای اصلیاش جز تغییرات لازم دست نمیزنم.
- توکن Cloudflare و inbox secret را دوباره در چت نمیآورم.

---

### 2026-11-30 — بازپیکربندی نسخه نصب‌شده توسط اسماعیل
- نسخه جدید توسط اسماعیل نصب شده بود (`C:\Program Files\Zcode Gateway`)، ولی دادهها در `%LOCALAPPDATA%\ZcodeGateway` میرفتند؛ تنظیمات ایمیل در پوشه قدیمی `Downloads\generator-data` مانده بود و اپ هیچ دامنه/توکانی نمیدید.
- وضعیت قبل: Doctor `blocked`، Email setup خالی، Pool `0/0`. دلیل اصلی: جابجایی data dir در نسخه نصبی (`installed.flag`) نه خرابی ورکر.
- اقدام:
  1. توکن Cloudflare، account id، دامنه `esmailsarhadi.xyz`، inbox URL و secret از فایل قدیمی خوانده شد (مقادیر در چت چاپ نشدند).
  2. از طریق API داخلی اپ (`/admin/dash/generator/mail/cf-credentials`, `/mail`, `/mail/routing`) دوباره ذخیره شد. چرخش دامنه (`rotate: true`) هم روشن شد تا دامنههای بعدی هم استفاده شوند.
  3. تست inbox: `ok=true`, HTTP 200. Routing catch-all روی ورکر `zai-mail` هنوز فعال است (چک خواندنی از Cloudflare).
  4. شش snapshot اکانت از `Downloads\generator-data\results` به فرمت snapshot تبدیل و وارد pool شدند؛ ولی z.ai همه آنها را `ZCode token revoked` اعلام کرد. بنابراین حذف شدند و pool عمداً خالی ماند (آمار دروغین «4 ready» ننویسی).
- باگ پیدا شده: `mail_config()` توکن/secret را برای UI پاک میکند، ولی Config Doctor همان خروجی پاکشده را چک میکرد → همیشه میگفت «no token saved». فیکس: `_doctor_mail_cfg()` در `api_dash.py` مقادیر زنده داخلی را به Doctor میدهد؛ خروجی Doctor از `redact()` میگذرد. دو تست اضافه شد: 58 passed.
- exe و Setup دوباره ساخته شدند (v3.0.0). تست ایزوله با `ZGW_DATA_DIR` و پورت 8890 نشان داد Doctor بعد از بارگذاری تنظیمات ایمیل: `cloudflare=ok`, `inbox=ok`, `wrangler=ok`, `mail_rotation=ok`. فقط `pool` و `packages` به دلیل نبود اکانت معتبر و نبود yaml در Python سیستم باقی ماندند.
- نتوانستم exe را مستقیم در `Program Files` کپی کنم (دسترسی رد شد). نسخه نصبشده قدیمی دوباره راهاندازی شد و تنظیمات ایمیل در آن سالم است؛ برای فیکس Doctor باید Setup جدید اجرا شود: `.local\dist\ZcodeGateway-Setup-3.0.0.exe`.
- تغییرات uncommitted مال اسماعیل/جلسه دیگری دستنخورده ماندند؛ تنها `api_dash.py` و انتهای فایل تست توسط من تغییر یافتند.

---

### 2026-11-30 09:15 — بازیابی اکانت‌ها + فیکس‌های Safe Mode، گزارش و UI
- **هیچ اکانتی پاک نشده بود.** پوشه `%LOCALAPPDATA%\ZcodeGateway\accounts` دقیقاً ۲۱ فایل داشت و بعد از restart همه ۲۱ به‌صورت ready بالا آمدند. علت خالی دیدن UI این بود که اپ برای تست build متوقف شده بود، نه حذف داده.
- ۱۵ فایل اکانت از `Downloads\accounts` به همان پوشه کپی شد (بدون overwrite فایل‌های تازه‌تر). بعد از `Reload pool`: **۳۶ اکانت، ۳۵ ready، ۱ dead** (فقط `kojaveh@gmail.com` با پیام `plan lost`).
- Safe Mode واقعی است: z.ai در ۰۸:۴۹ برای scope=`signup:ip` مقدار `retry_after_seconds=67245` (~۱۸h 40m) داده؛ unlock حدود ۰۳:۳۰ بامداد. هیچ دور زدنی انجام نشد.
- باگ `Internal Server Error` روی Resume: `guard()` بیرون از try صدا زده می‌شد و RuntimeError به 500 تبدیل می‌شد. حالا `_guard_rate_limit()` آن را به **409 با پیام واضح** تبدیل می‌کند و دکمه Resume در Safe Mode غیرفعال است.
- گزارش HTML باز نمی‌شد چون `window.open` بعد از `await fetch` توسط popup blocker مسدود می‌شد. `core/report.js` تب را همگام باز می‌کند و بعد blob را جایگزین می‌کند؛ لیست گزارش‌ها هم دکمه Open دارد.
- Doctor: به‌جای `mail_config()` ماسک‌شده از `mail_cfg` زنده استفاده می‌کند؛ پکیج‌ها با interpreter واقعی worker (`mgr.python_exe`) و لیست واقعی generator چک می‌شوند (yaml حذف شد)؛ مسیر generator از `mgr.gen_dir` خوانده می‌شود تا `_MEI...` قدیمی false negative ندهد.
- UI: انتخابگر تم در topbar، دکمه/کارت/بج صیقل‌خورده، نوار «Accounts folder» با Copy/Open، و دکمه «Import folder» در Accounts.
- تست‌ها: `61 passed`. Setup نهایی: `.local\dist\ZcodeGateway-Setup-3.0.0.exe`. اپ نصب‌شده فعلاً exe قدیمی دارد؛ برای اعمال این فیکس‌ها Setup جدید باید اجرا شود.

---

### 2026-11-30 09:35 — گزارش در مرورگر واقعی، کلید Safe Mode، ۱۰ تم و انیمیشن
- علت «Get an app to open this 'blob' link»: WebView2 لینک `blob:` را به ویندوز می‌دهد، نه به مرورگر. حالا گزارش با یک URL کوتاه‌عمر (`/reports/view/<token>`) و فراخوانی `webbrowser.open()` در **مرورگر پیش‌فرض** باز می‌شود؛ fallback هم تب واقعی است، نه blob.
- Safe Mode دستی: فایل `generator-data/safe_mode.json` + API `GET/POST /admin/dash/safe-mode`؛ کارت «Safe Mode» در Config Doctor با چک‌باکس و تأیید. خاموش کردن فقط قفل محلی را برمی‌دارد؛ محدودیت provider را تغییر نمی‌دهد.
- ۵ تم جدید (Ocean, Forest, Sunset, Nord, Cyber) به ۵ تم قبلی اضافه شد؛ مجموع ۱۰ تم. انتخابگر تم در topbar و Doctor.
- انیمیشن‌ها: ورود view، بالا آمدن کارت‌ها با stagger، breathe لوگو، pulse وضعیت، shine دکمه primary؛ با `prefers-reduced-motion` غیرفعال می‌شوند.
- تست نهایی روی exe ایزوله: `doctor overall=ok`، `link + /reports/view` = 200، `open` = ok، `safe-mode` off/on کار کرد، تم‌های جدید در باندل هستند. `63 passed`.
- Setup نهایی دوباره ساخته شد (`.local\dist\ZcodeGateway-Setup-3.0.0.exe`).

---

### 2026-11-30 10:20 — اتصال مدل‌های گیت‌وی به WorkBuddy
- WorkBuddy از Custom Model (OpenAI-compatible) پشتیبانی می‌کند؛ فایل `%USERPROFILE%\.workbuddy-ai\models.json`.
- دو مدل به آن اضافه شد: `GLM-5.3-Flash` و `GLM-5.4`، با `url=http://127.0.0.1:8788/v1` و همان client key محلی. هر دو tool-call، vision و reasoning را true دارند؛ max input 1,048,576 و max output به‌ترتیب 128k/131k.
- تست واقعی گیت‌وی: `/v1/models` هر دو مدل را داد، `/v1/chat/completions` (stream و tool call) هر دو 200 بودند.
- بکاپ قبل از تغییر: `models.json.bak-20261130-102021`. برای دیده شدن در WorkBuddy، کلاینت باید یک‌بار restart شود.

---

### 2026-11-30 11:25 — آپلود بیلد نهایی روی GitHub خود اسماعیل
- برنچ `artifacts/build-3.0.0` در fork `Esmail-sarhadi/AutoZcoder` ساخته شد (anchor برای release).
- Release عمومی پیش‌نمایش: tag `v3.0.0-build` — https://github.com/Esmail-sarhadi/AutoZcoder/releases/tag/v3.0.0-build
- فایل‌ها: `ZcodeGateway-Setup-3.0.0.exe` (103,917,716 bytes) و `ZcodeGateway-portable.exe` (102,577,763 bytes).
- SHA-256 (دستگاه محلی): Setup `2014fd15538823a2…`، Portable `d3494757de9cbcb0…` (کاربر می‌تواند با `certutil -hashfile` چک کند).
- API release از همان credential یار `git credential fill` استفاده کرد؛ توکن چاپ نشد.

---

### 2026-11-30 11:50 — ریپوی مستقل + سایت معرفی
- ریپوی جدید و غیر-fork ساخته شد: **`Esmail-sarhadi/zcode-gateway`** (فورک قبلی AutoZcoder دست‌نخورده ماند).
  - برنچ `main`: snapshot کامل سورس v3.0.0 (بدون captcha-mint.exe و node_modules — build artifacts).
  - برنچ `site-pages`: سایت معرفی، GitHub Pages فعال → **https://esmail-sarhadi.github.io/zcode-gateway/**
- سایت: هیرو با orb های متحرک و گرادیان، اسکرین‌شات‌های واقعی از داشبورد، گالری تم‌ها، quick start با کد، دانلود Setup/Portable با SHA، فوتر. یک‌فایله، بدون build step، فونت Inter + JetBrains Mono.
- Release `v3.0.0-build` در همین ریپو با هر دو اگزه ساخته و لینک‌های دانلود در سایت به آن وصله.
- سایت 200 برگرداند (index + تصاویر)؛ لینک‌های دانلود هم 302→200 هستند.

### 2026-11-30 12:30 — README گرافیکی در ریپوی مستقل
- ریپو `zcode-gateway` بازسازی شد: سورس از پوشه `code/` به ریشه منتقل شد (`git mv`) تا README در صفحه اصلی دیده شود.
- سه SVG دستساخته اضافه شد: `assets/hero.svg` (۱۲۸۰×۵۲۰: موکاپ داشبورد با health ring، KPI، sparkline، چیپ‌های API و نوار آمار)، `assets/architecture.svg` (دیاگرام جریان: کلاینت‌ها → گیت‌وی → pool → z.ai با خطوط گرادیان و دات‌های وضعیت)، `assets/badges.svg`.
- README جدید با شیلدز، جدول اسکرین‌شات، تم‌های collapsible، quick start دوزبانه (installer/portable/Linux)، نمونه کد OpenAI، جدول اتصال WorkBuddy و بخش credits/upstream.
- روی SVG ها با Playwright رندر و بازبینی چشمی شد؛ لیبل `round-robin / quota-aware` که با باکس acct-2 همپوشانی داشت جابجا شد.
- site-pages هم hero.svg و architecture.svg را گرفت؛ Pages همه 200. Release notes هم بخش Architecture اضافه شد.
- شاخه‌ها: `main` = کد+README، `site-pages` = سایت. هر دو روی `Esmail-sarhadi/zcode-gateway`.

### 2026-11-30 12:40 — بازطراحی کامل سایت
- سایت از یک لندینگ ساده به یک صفحه کاملاً تعاملی تبدیل شد (کامیت `7fcc2f7` روی site-pages):
  - نوار پیشرفت اسکرول بالای صفحه + دکمه بازگشت به بالا
  - ستاره‌های چشمک‌زن در هیرو + انیمیشن hue روی گرادیان تیتر و دکمه primary
  - نوار marquee با قابلیت‌ها (لوپ بی‌درز)
  - reveal on scroll با IntersectionObserver برای همه سکشن‌ها
  - شمارنده‌های انیمیشنی واقعی (۳۶ اکانت، ۳۹۶ درخواست، ۲۶.۷M توکن، ۱۱ چک، ۱۰ تم، ۶۳ تست) — همه اعداد واقعی
  - **سوییچر تم زنده**: کلیک روی چیپ Dark/Light/Ocean/Sunset/Cyber کل صفحه را با CSS vars دوباره رنگ می‌کند
  - **تب‌های Quick start**: Python / curl / WorkBuddy / Anthropic با دکمه Copy
  - بخش FAQ آکاردئونی (۵ سؤال واقعی) + CTA گرادیانی دانلود
  - hero-meta و عکس هیرو با perspective tilt؛ reduced-motion پشتیبانی می‌شود
- با Playwright چهار اسکرین‌شات تعاملی گرفته شد و بازبینی چشمی: هیرو، شمارنده‌ها، سوییچ تم به Cyber (کار کرد)، CTA. همه سالم.

### 2026-11-30 ~01:45 — ویدیوی لانچ با /brag-slim
- اسکیل `brag-slim` از latent-spaces/brag با `npx skills add` نصب شد (`.claude/skills/brag-slim`).
- طبق قوانین اسکیل: brag-plan.md (لحن polished، ۵ صحنه ۲۱ ثانیه، کات روی بیت 96BPM)، video.html (رندر pure-function-of-time با فریم‌های پروژه)، ۶۳۰ فریم PNG با Playwright، موسیقی سینتی‌سایز‌شده D-minor 96BPM با SFX روی کات‌ها (audio.wav)، مونتاژ ffmpeg → brag.mp4 (630 فریم، 1080p30، AAC) + brag.jpg پوستر (فریم 177 = صحنه ۲).
- باگ‌ها: مسیر تصاویر work/ دوبل شد (work/work)، و ID-selector های صحنه‌ها rule `.scene{display:none}` را می‌شکستند → همه به `.scene.on#sx` اسکوپ شدند.
- خروجی: `brag-output/` = brag-plan.md، brag.mp4 (2.6MB، ۲۱ ثانیه)، brag.jpg، share-copy.txt، work/ (فریم‌ها و استیل‌ها).

### 2026-12-11 12:30 — ادغام upstream 3.1.0 + نصب مجدد
- 34 کامیت upstream (`021d883..7173e54`) وارد برنچ `integrate-upstream-3.1` شد؛ ۵ تداخل (boot.js، doctor.js، mail.js، setup.js، تست داشبورد) دستی حل شد.
- Doctor قدیمی به `/admin/dash/doctor/legacy` منتقل شد تا route=new readiness API upstream (3.1.0) بماند؛ endpoint های Safe Mode و accounts-folder حفظ شدند. doctor.js با UI قدیمیasma + دکمه «Install or repair generator tools» و خواندن readiness/new API بازسازی شد.
- تست کامل: `1751 passed, 145 skipped` (بدون dashboard-playwright) + `63 passed` تست‌های الحاقی + 74 تست dashboard collect شد.
- Setup 3.1.0 ساخته شد: `.local/dist/ZcodeGateway-Setup-3.1.0.exe` (SHA256 `c87aa6de488d8907…`) و exe پرتابل (`78ba68c609bd5ed8…`).
- نصب machine-wide با /SILENT به دلیل/ethernet admin رد شد (exit=1)؛ نصب per-user با `/SILENT /CURRENTUSER` موفق (exit=0) → `%LOCALAPPDATA%\Programs\Zcode Gateway\ZcodeGateway.exe`. هش exe با بیلد یکی است. 178 اکانت و تنظیمات ایمیل دستنخورده.
- تست زنده: health 200، version 3.1.0، Doctor بدون نقص، start worker موفق؛ لاگ تا `finish_signup -> 200` و صدور token رفت. سپس WorkBuddy safe-delete hook پاکسازی پروفایل مرورگر worker را مسدود کرد (`SAFE_DELETE_BULK_CONFIRM_REQUIRED`) — مربوط به اجرای اپ از داخل محیط WorkBuddy است، نه باگ 3.1.0. اپ متوقف شد تا اسماعیل از Start Menu اجرا کند.

### 2026-12-11 12:40 — انتشار 3.1.0 روی ریپوی مستقل
- ریپوی `Esmail-sarhadi/zcode-gateway`: برنچ `release/3.1.0` (سورس کامل 3.1.0)، Release `v3.1.0` با Setup و Portable، لینک \\
  https://github.com/Esmail-sarhadi/zcode-gateway/releases/tag/v3.1.0
- README و سایت (site-pages) هم لینک‌های دانلود و هشها را به 3.1.0 updating شدند.
- لینک دانلود Setup با curl بررسی شد (302→200).
