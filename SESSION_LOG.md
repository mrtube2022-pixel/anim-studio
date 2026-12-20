# ARA AGENT — Session & Progress Log

> این فایل به‌صورت خودکار پس از هر تغییر مهم به‌روزرسانی و روی گیتهاب پوش می‌شود تا روی هر سیستمی، ایجنت دقیقاً بداند الان در چه نقطه‌ای از پروژه هستیم.

## وضعیت فعلی (2026-12-20)
- **مخزن گیتهاب (خصوصی):** `https://github.com/mrtube2022-pixel/anim-studio` (شاخه `main`)
- **وضعیت تست‌ها و بیلد:** ۵۰ از ۵۰ تست بک‌اند پاس (`unittest discover -s tests -v`).
- **تغییر جدید (2026-12-20) — پشتیبانی از فراخوانی رفرنس‌ها با `@` در چت معمولی (بدون ساخت Project):**
  - در `backend/config.py`: افزودن تنظیم پیش‌فرض `web_reuse_refs_in_chat: True`.
  - در `backend/providers/web_provider.py` (`generate_image`): وقتی `web_use_chatgpt_projects=False` و `web_reuse_refs_in_chat=True` باشد، برای اولین تصویر فایل‌های رفرنس با نام انگلیسی در یک چت جدید معمولی آپلود و هش `SHA-256` آن در `chatgpt_project_sync` ذخیره می‌شود؛ در تصاویر بعدی (هرکدام در چت کاملاً جدید و مستقل) ابتدا با `@` از حافظه ChatGPT فراخوانی می‌شوند و در صورت نبود گزینه در منوی `@`، به‌طور خودکار به آپلود مستقیم برمی‌گردد و با cooldown ده دقیقه‌ای از تکرار خطا جلوگیری می‌کند.
  - در `tests/test_studio_features.py`: افزودن تست `test_regular_chat_ref_upload_once_and_at_mention_reuse` (پوشش ۵ سناریو: آپلود اول، استفاده مجدد با `@`، تغییر رفرنس، fallback و cooldown).
  - گام بعدی: تست عملی روی اکانت وب ChatGPT واقعی (با `web_use_chatgpt_projects=False`).
- **تغییر قبلی (2026-12-20) — بهینه‌سازی انتخاب فایل‌های رفرنس از منوی `@` در ChatGPT Projects:**
  - جداسازی منطق انتخاب گزینه منوی `@` در تابع خالص `pick_mention_index` (`web_provider.py`) + تست `test_mention_menu_item_selection`.
  - در `backend/providers/web_provider.py` (`_send_with_mentions`): اضافه کردن بررسی `is_visible()` برای گزینه‌های منوی `@` تا المان‌های مخفی باعث خطا یا تایم‌اوت نشوند، افزایش دامنه بررسی از ۱۰ به ۱۵ آیتم، و اولویت‌بندی سه‌مرحله‌ای تطبیق (`exact filename` → `exact stem token` → `substring`) برای جلوگیری از انتخاب اشتباه در نام‌های مشابه.
  - گام بعدی: تست عملی روی یک اکانت واقعی وب ChatGPT هنگام اجرای پروژه.
- **تغییر قبلی (2026-12-19) — اصلاح راه‌اندازی خودکار سرویس پس‌زمینه CEP پریمیر (v1.2.0):**
  - در `backend/premiere_cep/CSXS/manifest.xml`: ارتقا به `1.2.0`، افزودن `<Geometry>` الزامی به بلوک `<UI><Type>Custom</Type></UI>` اکستنشن پس‌زمینه `com.araagent.premiere.service` و تکمیل رویدادهای `<StartOn>` مخصوص پریمیر (`com.adobe.csxs.events.ApplicationActivate`، `com.adobe.csxs.events.ApplicationInitialized`، `com.adobe.csxs.events.AppOnline` و `applicationActivate`).
  - در `backend/premiere_cep/js/main.js`: جلوگیری از مصرف صف `/api/premiere/pending` تا زمانی که `window.__adobe_cep__.evalScript` آماده نشده باشد.
  - در `backend/premiere_cep/jsx/host.jsx`: ایجاد خودکار پوشه والد `.prproj` (`pf.parent.create()`) و بازگرداندن پیام خطای واضح در صورت شکست `app.openDocument` یا `app.newProject`.
  - به‌روزرسانی تست `test_cep_background_service_and_auto_update` در `tests/test_premiere_detection.py` (۱۲ از ۱۲ تست پریمیر پاس).
- **تغییر قبلی (2026-12-19) — فوکوس روی پنجره پریمیر و حذف باز شدن ناخواسته پوشه (Explorer) هنگام نصب بودن CEP:**
  - افزودن `focus_premiere_window()` (و `_premiere_pids()`) در `backend/pipeline/premiere.py` برای آوردن پنجره اصلی پریمیر به جلو وقتی از قبل باز است.
  - اصلاح `launch_premiere()`: در صورت نصب بودن پلاگین CEP، هنگام کلیک روی «باز کردن در پریمیر و چیدمان ریل»، فقط پریمیر باز یا فوکوس می‌شود و دیگر پنجره File Explorer روی آن باز نمی‌شود (پوشه فقط در حالت نبود پلاگین CEP یا با دکمه اختصاصی نمایش پوشه باز می‌شود).
  - افزودن تست `test_launch_premiere_focuses_running_and_skips_explorer_when_cep_installed` در `tests/test_premiere_detection.py` و پچ `is_cep_installed=False` در `test_studio.py`.
- **تغییر قبلی (2026-12-19) — سرویس پس‌زمینه خودکار CEP پریمیر (v1.1.0) و ساخت پروژه بر اساس نام پروژه/قسمت:**
  - ارتقای `backend/premiere_cep/CSXS/manifest.xml` به نسخه `1.1.0` و افزودن اکستنشن نامرئی `com.araagent.premiere.service` (`<Type>Custom</Type>`, `<AutoVisible>false</AutoVisible>`, `<StartOn><Event>applicationActivate</Event></StartOn>`) همراه با `backend/premiere_cep/service.html` تا به محض باز شدن پریمیر، حتی بدون باز کردن دستی پنل، خودکار متصل شود و تایم‌لاین را روی ریل بچیند.
  - ایمن‌سازی `araImportXml` در `backend/premiere_cep/jsx/host.jsx`: بررسی وجود XML، باز کردن `.prproj` موجود با `app.openDocument` یا ساخت `.prproj` جدید با `app.newProject`، بررسی آماده بودن `app.project.rootItem` و ذخیره خودکار (`app.project.save()`).
  - در `backend/pipeline/premiere.py`: افزودن `ensure_cep_up_to_date()` (اجرای خودکار در `launch_premiere`)، یکتاسازی کارهای تکراری `import_xml` در `enqueue_premiere_job` و نام‌گذاری `.prproj` به صورت `<project_name>_<episode_name>.prproj`.
  - پاس دادن `project_name` از `backend/pipeline/queue.py` و `backend/app.py` به `launch_premiere`.
  - افزودن تست‌های واحد `test_enqueue_premiere_job_dedup_and_project_episode_naming` و `test_cep_background_service_and_auto_update` در `tests/test_premiere_detection.py`.
- **تغییر قبلی (2026-12-19) — بهبود فرایند لاگین مستقیم ChatGPT Web و رفع مشکل نام‌گذاری پروژه:**
  - **لاگین مستقیم ChatGPT Web:**
    - باز کردن مستقیم صفحه ورود `https://chatgpt.com/auth/login` در `open_login` و فعال‌سازی تب جدید با CDP (`/json/activate/{tab_id}`) در صورت باز بودن مرورگر.
    - افزودن `_assist_login_page` در `start_login_watcher` (و سلکتورهای `login_url` و `login_email_input` در `web_selectors.json`):
      - آوردن پنجره/تب ورود به جلو (`bring_to_front`) یک‌بار.
      - کلیک خودکار روی دکمه `Log in` در صورت ریدایرکت به صفحه مهمان `chatgpt.com`.
      - پر کردن خودکار فیلد ایمیل (یک‌بار، بدون کلیک خودکار روی Continue تا گزینه Continue with Google همچنان در دسترس بماند، و بدون بازنویسی مقدار قبلی).
    - حفظ بستن خودکار مرورگر لاگین پس از ذخیره نشست موفق (`Browser.close`).
    - افزودن تست واحد `test_direct_login_url_focus_and_email_autofill` در `tests/test_studio.py`.
  - **نام‌گذاری پروژه و همگام‌سازی `english_slug`:**
    - در `backend/app.py` (`update_project`): هنگام تغییر `name`، اگر `english_slug` هنوز خودکار تولیدشده یا خالی باشد، خودکار با نام جدید همگام می‌شود؛ و اگر کاربر `english_slug` سفارشی ثبت کرده باشد، حفظ می‌شود.
    - در `frontend/src/components/SettingsModal.tsx`: جلوگیری از پاک شدن تایپ ذخیره‌نشده توسط رفرش پس‌زمینه (`dirtyProjFieldsRef`)، استفاده از پاسخ سرور در `saveProjectPatch`، افزودن `saveProjectIdentity` برای ذخیره یکجای فیلدهای نام/توضیح/نام انگلیسی (با Enter یا دکمه ذخیره)، و افزودن `dir="ltr"` روی فیلد نام انگلیسی.
    - افزودن تست واحد `test_project_rename_syncs_auto_english_slug_and_preserves_custom` در `tests/test_studio.py`.
- **قابلیت‌های تکمیل‌شده و فعال:**
  1. بازطراحی اکسل راست‌چین مرحله ۱ و ۲ + اصلاح جهت تاریخ شمسی (`YYYY/MM/DD` ایزوله LTR در سلول `A2`).
  2. تشخیص پرتابل جدیدترین نسخه Adobe Premiere Pro روی هر سیستم ویندوزی + پلاگین یک‌کلیکی `ARA AGENT` (CEP Extension) + حالت مدت ثابت (`4s`) / زمان‌بندی دکوپاژ (`>= 1.5s`).
  3. مرحله ۵ اختیاری: ساخت ویدیو با هوش مصنوعی (API + سایت‌های دستی مثل Flow/Seedance با جدول مجزای `video_accounts` و پروفایل کروم ایزوله + لوگوی ویدیوساز + اتصال به ریل پریمیر).
  4. هم‌زمانی خودکار نامحدود روی تمام اکانت‌های فعال و لاگین‌شده + بازطراحی لیست اکانت‌های متصل و ۹ پروفایل کروم سیستم با نماد رسمی کروم.
  5. ذخیره یک‌باره رفرنس‌ها در پروژه ChatGPT با نام انگلیسی پروژه (`english_name`)، چک `SHA-256` و فراخوانی با `@` (با بازگشت خودکار به آپلود مستقیم در صورت نبود پشتیبانی).
  6. ابعاد پروژه (`16:9`، `9:16`، `1:1`، `4:3`، `3:4`، `21:9`، `سفارشی`) با آیکون در ساخت پروژه و تغییر حین کار + ایزوله‌سازی LTR اعداد ابعاد.
  7. آپلود نریشن صوتی در دکوپاژ با محاسبه خودکار مدت، پخش‌کننده کوچک و انتقال خودکار به ترک `A1` پریمیر (بدون دکمه تبدیل صدا به متن).
  8. سبک کارگردانی هوشمند (`smart`) با تحلیل هدف نویسنده، یادگیری از دکوپاژهای قبلی و کلید قابل تنظیم `style_auto_grow`.
  9. حالت تست مستقل مراحل (`free_stage_testing`) از تنظیمات (پیش‌فرض خاموش، بدون نمایش بنر در صفحه اصلی).
  10. پاک‌سازی متن‌های اضافه در صفحه شروع قسمت جدید (`App.tsx`: خلاصه شدن عنوان مراحل ۲ و ۵، برچسب‌های کوتاه صدا و متن، حذف فوتر خلاصه).

## گام بعدی
- آماده ادامه توسعه یا تست روی سیستم فعلی یا هر سیستم جدید پس از `git clone` / `update.bat`.
