# درخواست Pull Request: AutoZCoder، از یک اگزه قابل حمل به یک ابزار قابل نگهداری

> نویسنده پیشنهاد: اسماعیل سرحدی
> تاریخ: 2026-11-29
> شاخه پیشنهادی: `esmail/pr-overhaul`
> وضعیت: **پیشنهاد فازبندیشده**. فاز ۱ در همین PR اجرا میشود؛ فازهای بعدی در PRهای جداگانه.

---

## 1. چرا این PR؟

AutoZCoder هسته Gateway خوبی دارد، ولی تجربه کاربری و اوتوماسیون آن برای استفاده جدی آماده نیست:

- اگزه portable است و `config.yaml`، `accounts/`، `logs/`، `gateway.db` و `generator-data/` را **کنار فایل اجرایی** میسازد. همیشه همان پوشه Downloads شلوغ میشود.
- کاربر نمیداند آیا محیطش درست است یا نه؛ تا وقتی چیزی نشکند، خبری نیست.
- بعد از Auto Generate، اکانتهای qualified ساخته و ذخیره میشوند ولی **pool خودکار reload نمیشود**؛ داشبورد تعداد قدیمی نشان میدهد. (امشب با `POST /admin/pool/reload` دیدیم: ۳ اکانت روی دیسک بود، ۲ تا در حافظه.)
- لاگها متنی پراکندهاند، خروجی قابل خواندن برای انسان ندارند، و secretها گاهی در آنها میمانند.
- UI پر از برچسبهای فنی است (`ip_source`, `failure_limit`, `device_mid`) و کاربر تازهکار گیج میشود.
- `mail-worker` تست ندارد؛ `npm test` عملاً `exit 1` است.
-  god-fileها (`generator.py` ~۴٬۸۰۰ خط، `api_dash.py` ~۲٬۲۰۳، `gui.py` ~۱٬۹۹۶) هر تغییری را سخت میکنند.
- ۴۹ مورد `except Exception: pass` خطاها را بیصدا میخورند.

---

## 2. مرزهای صریح این پیشنهاد

من **هیچ قابلیت جدیدی برای** موارد زیر نمینویسم:

- دور زدن کپچا یا تقویت `captcha_solver`
- چرخش IP / پروکسی برای فرار از `SIGNUP_RATE_LIMITED`
- claim خودکار پلن رایگان یا ساخت انبوه اکانت

دلیل: همانطور که در بررسی کد گفتم، این بخش بیشترین ریسک ToS/حقوقی و کمترین کیفیت کد را دارد. پیشنهاد من این است که انرژی روی **هسته Gateway، نصب، پیکربندی، لاگ، گزارش و UI** برود.

---

## 3. فاز ۱ — نصب و چیدمان داده (در همین PR)

### 3.1 حالت نصبی
- اسکریپت `scripts/install/windows_install.py` (فقط ASCII در مسیرها، بدون `.ps1` غیر ASCII):
  - اگزه را به `%LOCALAPPDATA%\ZcodeGateway\app\ZcodeGateway.exe` کپی میکند.
  - دادهها را به `%LOCALAPPDATA%\ZcodeGateway\data\` منتقل میکند.
  - میانبر دسکتاپ و Start Menu میسازد.
  - نسخه قبلی portable را شناسایی و با تأیید کاربر migrate میکند (کپی، نه حذف).
- پرچم `--portable` حفظ میشود تا کسانی که اگزه را کنار خودشان میخواهند، همان رفتار قدیمی را داشته باشند.

### 3.2 جداسازی مسیرها
- `paths.py`: `data_dir()` به ترتیب از `ZGW_DATA_DIR`، پوشه نصب، و `%LOCALAPPDATA%` استفاده میکند.
- `app_dir()` فقط برای فایلهای اجرایی است، نه داده.

### 3.3 معیار پذیرش
- اجرای نصاب روی یک پوشه تمیز، dashboard روی `127.0.0.1:8788/dash` بالا میآید.
- اجرای مجدد نصاب، دادهها را پاک نمیکند.
- حالت portable masih کار میکند.

### 3.4 نصاب واقعی ویندوز — Inno Setup (در همین PR)
علاوه بر اسکریپت پایتونی بالا، یک **Setup.exe واقعی** هم ساخته می‌شود:

- `scripts/installer/zcode-gateway.iss`: نصب پیش‌فرض در Program Files با گزینه «فقط برای من» بدون UAC (`PrivilegesRequiredOverridesAllowed`)، ارتباط با `AppMutex` برنامه برای بستن نسخه در حال اجرا، میانبر Start Menu/دسکتاپ، و autostart اختیاری.
- `scripts/installer/make_wizard_images.py`: تصاویر ویزارد (164×314 و 55×55) هم‌رنگ برند داشبورد، تولید خودکار در هر بیلد.
- `scripts/installer/build_installer.ps1`: نسخه را از `zcode_gateway.__version__` می‌خواند، exe را می‌سازد و با ISCC کامپایل می‌کند؛ خروجی `.local/dist/ZcodeGateway-Setup-<version>.exe`.
- `installed.flag` کنار exe: نسخه نصبی داده‌ها را در `%LOCALAPPDATA%\ZcodeGateway` نگه می‌دارد؛ حذف یا آپدیت برنامه به اکانت‌ها دست نمی‌زند. نسخه portable همان رفتار قبلی (داده کنار exe) را دارد.
- تست دودی: نصب بی‌صدا با `/CURRENTUSER`، اجرای سالم، سپس حذف تمیز و باقی‌ماندن داده‌ها.

---

## 4. فاز ۲ — Config Doctor (تشخیص هوشمند)

یک صفحه واحد «**پزشک تنظیمات**» که با یک دکمه everything را چک میکند:

| چک | آنچه نشان میدهد |
|---|---|
| Python و نسخه | آیا generator میتواند اجرا شود |
| پکیجها (`playwright`, `ddddocr`, ...) | نصب نشدهاند |
| Chromium | دانلود شده / نشده |
| Node و wrangler | برای mail worker |
| توکن Cloudflare | معتبر است؟ دسترسیهای لازم را دارد؟ |
| دامنه و Email Routing | MX و catch-all درست متصلاند؟ |
| Inbox | `/inbox` با secret جواب میدهد؟ |
| AI judge | یک اکانت واقعی و vision دارد؟ |
| Pool | چند اکانت ready است؟ |

خروجی: چکلیست سبز/زرد/قرمز + دکمه «**خودکار تعمیر کن**» برای موارد امن (نصب پکیج، دانلود Chromium، تنظیم inbox).

> چک توکن Cloudflare **هیچوقت مقدار توکن را چاپ نمیکند**؛ فقط میگوید معتبر است یا کدام scope کم است.

- اجرای همه چک‌ها روی ویندوز بدون پنجره کنسول (`CREATE_NO_WINDOW` + `STARTUPINFO`): exe پنجره‌ای است و هر spawn بدون این فلگ یک cmd فلش می‌زد. همین برای sidecar کپچا و taskkill هم اعمال شد.
- نتیجه Doctor در Overview بین pollهای ۱۰ ثانیه‌ای کش می‌شود و فقط با «Run health check»، Repair یا ورود مجدد به صفحه دوباره اجرا می‌شود؛ قبلاً هر ۱۰ ثانیه چند پروسه Python/Node تازه spawn می‌شد.

---

## 5. فاز ۳ — اوتوماسیون قابل اعتماد

### 5.1 رفع باگ reload (فوری)
- بعد از اتمام Auto Generate، اگر `qualified > 0`، فراخوانی `state.pool.reload()` بهصورت sync قبل از بستن session.
- دکمه «Reload pool» بعد از هر run بهصورت خودکار زده شود.

### 5.2 Adaptive concurrency و timeout
- محدودیت سخت: `concurrency ≤ 5` در UI (پیشنهاد ۳).
- timeout پیشفرض ۱۸۰۰ ثانیه (نه ۹۰۰).
- تشخیص «deadline به زودی» و تمدید هوشمند تا ۳۰ دقیقه برای workerهایی که `finish_signup` را 200 گرفتهاند.

### 5.3 طبقهبندی شکست
بهجای `timeout` کلی:
- `captcha_timeout`
- `signup_timeout`
- `email_timeout`
- `finish_signup_timeout`
- `plan_check_timeout`

### 5.4 Checkpoint / Resume
- ذخیره وضعیت هر attempt در `state.json`، امکان ادامه بعد از restart.

---

## 5ب. فاز ۳ب — Safe Mode و چرخش دامنه

- **Safe Mode**: وقتی `SIGNUP_RATE_LIMITED` دیده شود، START تا زمان آزاد شدن IP مسدود میشود و شمارش معکوس نشان داده میشود. جای دور زدن محدودیت، احترام به آن است.
- **Compliance Notice**: هشدار کوتاه داخل UI درباره قوانین سرویسدهنده.
- **چرخش دامنه**: چک/new Doctor `mail_rotation` وقتی چند دامنهRotate نشدهاند هشدار میدهد و دکمه Repair آنرا روشن میکند. دکمه «Use first» هم تعیین میکند کدام دامنه اول چرخه باشد.
- **Environment setup**: پیام خوانای فارسی برای خطای `ResolutionImpossible` روی Python 3.9.

---

## 6. فاز ۴ — لاگ و گزارش HTML هوشمند

### 6.1 لاگ ساختاریافته
- لاگها علاوه بر متن، به JSONL هم نوشته شوند: `logs/auto_<id>.jsonl`.
- فیلدها: `ts`, `level`, `worker`, `stage`, `event`, `duration_ms`, `redacted=true`.

### 6.2 Sanitization
- قبل از نوشتن، regexهای `[REDACTED]` موجود را گسترش بده: توکن، inbox secret، JWT، `captcha_verify_param`، password.

### 6.3 گزارش HTML
- `scripts/report/generate_html.py`:
  - ورودی: پوشه logs + auto status
  - خروجی: `reports/run_<id>.html`
  - محتوا: خلاصه (qualified/failed/timeout)، نمودار timelines، جدول workerها، لینک به لاگ هر worker، هشدارها.
  - فاقد هرگونه secret.
- دکمه «**گزارش HTML**» در Auto Generate.

---

## 7. فاز ۵ — UI/UX

- Wizard سه مرحلهای: **نصب → پزشک تنظیمات → اولین اجرا**.
- برچسبهای ساده: بجای `ip_source` → «از کدام IP برویم؟»؛ بجای `failure_limit` → «بعد از چند شکست متوقف شو؟».
- Topology diagram کوچک: Gateway ← اکانتها ← ورکرها.
- Status chipها: `Ready`, `Cooling`, `Rate limited`, `Needs attention`.
- RTL کامل برای فارسی (existing preference).
- Empty-stateها: وقتی اکانت یا ورکری نیست، متن بگوید «اولین اکانتت را اضافه کن».

---

## 8. فاز ۶ — ۱۰ قابلیت خلاقانه (غیر تهاجمی)

1. **Config Doctor** (بالا)
2. **HTML Run Report** (بالا)
3. **Quota Forecast** — تخمین زمان تمام شدن توکن براساس مصرف اخیر
4. **Model Health Score** — هر مدلbrای هر اکانت امتیاز سلامت بگیرد
5. **Smart Routing Advisor** — پیشنهاد strategy براساس الگوی 405/529
6. **Maintenance Calendar** — نمایش reset time پلنها در تقویم
7. **Secure Export/Import Bundle** — خروجی کاملاً رمزگذاریشده، بدون secret خام
8. **Audit Log** — چه کسی کلید admin را کی استفاده کرد
9. **Safe Mode** — غیرفعال کردن خودکار generator وقتی rate-limit دیده شد
10. **Local Docs Search** — جستجو در مستندات داخل داشبورد

> هیچکدام از اینها کپچا یا محدودیت IP را دور نمیزنند.

### فاز ۶ب — ۱۰ قابلیت کاربردی 다른 (درخواست دوم اسماعیل)

همانطور که اسماعیل خواست، ۱۰ قابلیت تازه جذاب و عملی هم اضافه میشود:

1. **رنگبندی لاگ هوشمند** — خطوط موفقیت سبز، خطا قرمز، هشدار زرد، پیشرفت آبی؛ برای live log و هر worker card یکسان.
2. **فیلتر سطح لاگ** — All / Progress / Success / Warnings / Errors با یک.select کوچک.
3. **انتخاب تم ۵گانه** — Dark, Light, Midnight, Sepia, High-contrast؛ انتخاب ذخیره میشود.
4. **گزارش HTML در داخل داشبورد** — دکمه «HTML report» در Auto Generate و در Config Doctor.
5. **Config Doctor صفحه** — همان چکلیست بالا با دکمه «Repair what is safe».
6. **Collapse finished workers** — پنهان کردن ورکرهای تمامشده با یک دکمه.
7. **جستجوی ایمیل در ورکرها** — پیدا کردن سریع یک attempt.
8. **Copy clean log** — کپی لاگ بدون secretها.
9. **Run comparison** — مقایسه دو اجرا از نظر qualified/timeout.
10. **Daily digest** — خلاصه روزانه از آخرین اجرا در بالای صفحه.

> موارد ۱-۵ در همین برش پیادهایم; ۶-۱۰ در فاز ۶ب کامل میشوند.

---

## 9. فاز ۷ — رفع باگهای شناختهشده

| باگ | محل | وضعیت در این PR |
|---|---|---|
| Auto run pool reload نشد | `api_dash.py` auto endpoints | ✅ رفع میشود |
| `mail-worker` تست ندارد | `mail-worker/package.json` | ✅ تست اضافه میشود |
| ۴۹ تا `except Exception: pass` | `zcode_gateway/*.py` | در فاز ۷ لاگ هشدار اضافه میشود |
| god-file `api_dash.py` | — | استخراج mail logic به `mail_service.py` در فاز ۷ |
| secretها plaintext | `accounts_dir.py` | فاز ۸: DPAPI/keyring |
| `locate` اجرای دلخواه `main.py` | `api_dash.py` | فاز ۸: گزینه امن |
| لاگ 503 AI judge نویز زیاد | generator | فاز ۳: طبقهبندی |

---

## 10. فاز ۸ — نقشه تست (واقعیت ۲۵۰۰)

پروژه الان **۱٬۰۷۱ تست** دارد. هدف ۲۵۰۰ تست در **چند release** قابل دستیابی است، نه در یک PR:

| فاز | تعداد تستهای جدید |
|---|---|
| فاز ۱ (نصب) | ۳۰ |
| فاز ۲ (doctor) | ۱۲۰ |
| فاز ۳ (automation) | ۲۰۰ |
| فاز ۴ (report/sanitize) | ۱۵۰ |
| فاز ۵ (UI smoke) | ۱۰۰ |
| فاز ۶ (features) | ۳۰۰ |
| فاز ۷ (bug fixes) | ۲۰۰ |
| فاز ۸ (security) | ۳۰۰ |
| **جمع هدف** | **≈ ۱٬۴۰۰new + ۱٬۰۷۱existing ≈ ۲٬۴۷۱** |

برای رسیدن به ۲۵۰۰exact، فاز ۹ (فشار/انtegration) ≈ ۱۰۰ تست اضافه میکند.

**در همین PR**: ۵۶ تست معنیدار برای فاز ۱، رفع باگ reload، report generator، Config Doctor، Safe Mode و چرخش دامنه اضافه میشود (همه ۵۶ تا اجرا و سبز شدند). عددسازی نمیکنم.

نتیجه اجرای کامل سورس روی Python 3.13: **۱٬۵۲۴ تست passed، ۱۷۳ skipped**؛ به‌علاوه ۲ تست جدید داشبورد (`test_every_dashboard_view_module_parses` و `test_config_doctor_mounts_checks`) که جداگانه اجرا و سبز شدند. تعدادی تست قدیمی در اجرای تکجریانی کامل، وابسته به ترتیب اجرا هستند (در اجرای جداگانه همان ماژولها سبزاند).

---

## 11. معیارهای پذیرش کلی

- `python -m pytest tests -q` روی Windows و Linux سبز.
- نصاب روی پوشه تمیز و روی نصب قبلی بدون از دست دادن دادهها کار میکند.
- Auto Generate بعد از run، pool را خودکار reload میکند.
- گزاره HTML بدون secret تولید میشود.
- مستندات فارسی/انگلیسی بهروز.

---

## 12. ریسکها

- تغییر مسیر دادهها میتواند نصبهای قدیمی را بشکند → migration با backup.
- god-fileهاreview را کند میکنند → PRهای کوچکتر.
- ریسک ToS Generator همچنان پابرجاست → مرز section 2.
