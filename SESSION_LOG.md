# ARA AGENT — Session & Progress Log

> این فایل به‌صورت خودکار پس از هر تغییر مهم به‌روزرسانی و روی گیتهاب پوش می‌شود تا روی هر سیستمی، ایجنت دقیقاً بداند الان در چه نقطه‌ای از پروژه هستیم.

## وضعیت فعلی (2026-12-22)
- **مخزن گیتهاب (خصوصی):** `https://github.com/mrtube2022-pixel/anim-studio` (شاخه `main`)
- **وضعیت تست‌ها و بیلد:** ۶۱ از ۶۱ تست بک‌اند پاس (`unittest discover -s tests -v`) + `tsc --noEmit` و بیلد فرانت‌اند Vite بدون خطا.
- **تغییر جدید (2026-12-22) — هم‌ترازی دقیق آفلاین صدا با متن پلان‌ها (faster-whisper `medium`) و چیدمان بدون درز در پریمیر:**
  - نصب `faster-whisper>=1.1.0` در `.venv` (Python 3.14) و افزودن به `requirements.txt`.
  - افزودن تنظیمات `audio_align_model="medium"`، `audio_align_auto=True` و `WHISPER_MODELS_DIR` در `backend/config.py` + ستون‌های `audio_align_status` و `audio_align_error` در `backend/db.py`.
  - ساخت `backend/pipeline/audio_align.py` برای استخراج زمان سطح کلمه از صدای فارسی (کاملاً آفلاین، بدون تغییر متن کاربر) و تراز دقیق پلان‌ها به‌صورت پیوسته و بدون فاصله سیاه روی ریل (`start[0]=0.0`, `end[i]=start[i+1]`).
  - ارتقای `backend/pipeline/premiere.py` (`build_premiere_xml`) برای محاسبه تجمعی فریم‌ها (`target_end_frame - frame_cursor`) تا در پروژه‌های طولانی هیچ خطای جمع‌شونده‌ای روی ترک `V1` رخ ندهد.
  - افزودن اندپوینت `POST /api/episodes/{eid}/align_audio` و اجرای خودکار در پس‌زمینه پس از آپلود نریشن صوتی (`backend/app.py`) + انتخاب خودکار `timing_mode="decoupage"` در پریمیر وقتی `audio_align_status == "done"`.
  - افزودن نشانگر وضعیت (`هم‌ترازی با صدا...` / `زمان‌بندی دقیق ✓`) و دکمه `هم‌ترازی با صدا` در `DecoupageEditor.tsx` و مرحله ۴ `Gallery.tsx` (بدون دکمه «تبدیل صدا به متن»).
  - افزودن ۳ تست جدید در `tests/test_audio_align.py`.
- **تغییر قبلی (2026-12-22) — حذف ردیف وضعیت نصب پلاگین پریمیر در مرحله ۴:**
  - در `frontend/src/components/Gallery.tsx`: ردیف نشانگر `پلاگین نصب است (Window → Extensions → ARA AGENT)` و دکمه `نصب مجدد` حذف شد؛ اکنون این ردیف فقط زمانی نمایش داده می‌شود که پلاگین هنوز نصب نباشد (`bridge && !bridge.installed`) تا فقط دکمه نصب ۱-کلیکی دیده شود.
- **تغییر قبلی (2026-12-20) — پاک‌سازی متن‌های اضافی، ادغام کارت اکانت‌ها+گزارش و بازطراحی دو‌ستونه تنظیمات:**
  1. **ادغام کارت «گزارش تولید تصویر» و «اکانت‌ها» (`SettingsModal.tsx`, `index.css`):** حذف کارت تکراری بالایی و ادغام آمار کل/دوره/درصد سهم + نوار پیشرفت ظریف `4px` داخل لبه پایین هر کارت اکانت، با خلاصه جمع‌وجور در هدر کارت تاشوی `اکانت‌ها`.
  2. **بازطراحی دو‌ستونه تنظیمات (`SettingsModal.tsx`, `index.css`):** جایگزینی ۷ تب درهم هدر با سایدبار عمودی باریک در سمت راست (`پروژه`، `پرامپت و رفرنس`، `یادگیری`، `باید / نباید`، `اکانت‌ها`، `ویدیو`، `سراسری`) و گروه‌بندی تنظیمات `پروژه` و `سراسری` داخل کارت‌های مرتب (`settings-section-card`).
  3. **حذف متن‌ها و توضیحات اضافی در سراسر رابط کاربری:** حذف بنرهای توضیحی، زیرنویس‌های طولانی کلیدها و placeholderهای مثال از `SettingsModal.tsx`، `ProjectsDashboard.tsx`، `DecoupageEditor.tsx`، `Gallery.tsx` و `HealthModal.tsx` بدون تغییر در عملکرد قابلیت‌ها.
- **تغییر قبلی (2026-12-20) — ارتقای ۴محوری کل ایجنت (ARA AGENT v2.0 — افزایشی، بدون تغییر مخرب در مسیر فعلی):**
  1. **حافظه هوشمند دوزبانه (`backend/pipeline/memory.py`):** بازیابی مشابهت‌محور (TF-IDF فارسی/انگلیسی با نرمال‌سازی نیم‌فاصله) از میان تمام تصاویر تاییدشده پروژه به‌جای فقط ۸ تای آخر، و تزریق مرتبط‌ترین الگوها به `decoupage.py`.
  2. **شناسنامه بصری قسمت (`visual_bible`) و پاس منتقد اختیاری (`director_critic_pass`):** افزودن `extract_episode_visual_bible` و `critique_and_refine_prompts` در `decoupage.py` + اندپوینت `POST /api/episodes/{eid}/visual_bible` + کارت تاشوی شناسنامه بصری در `DecoupageEditor.tsx`. (کلید `director_critic_pass` به‌صورت پیش‌فرض خاموش است تا سرعت و خلاقیت دست‌نخورده ChatGPT در پاس اول حفظ شود و متن خام Visual Bible وارد پرامپت ساخت تصویر در `queue.py` نشود.)
  3. **ناظر بصری هیبریدی غیرمسدودکننده (`backend/pipeline/visual_qa.py`):** بررسی فنی محلی سریع با Pillow (سلامت فایل، وضوح، ابعاد، تشخیص تصویر خالی/تک‌رنگ و تاری) + ارزیابی بینایی API در صورت وجود کلید Gemini/OpenAI API (**بدون مصرف سهمیه وب ChatGPT**). ذخیره `qa_score`/`qa_notes`/`qa_provider` در پس‌زمینه صف، نمایش badge امتیاز `QA` و دکمه بررسی دستی در `Gallery.tsx`، و کلید `qa_auto_regen` (پیش‌فرض خاموش، حداکثر ۱ بار).
  4. **هاب کامل MCP (۱۰ ابزار):** ارتقای `backend/mcp_server.py` به ۱۰ ابزار استودیو (`list_projects`، `get_project_style_memory`، `get_approved_visual_examples` با جستجوی هوشمند، `list_episodes`، `get_episode_details`، `update_plan`، `list_episode_characters`، `record_image_feedback`، `get_accounts_report`، `trigger_premiere_export`) + منابع `visual_bible` و `memory` + پرامپت کارگردانی + اندپوینت `GET /api/mcp/config` و کارت ۱-کلیکی «کپی کانفیگ MCP» در تب یادگیری (`SettingsModal.tsx`).
  5. **امتیازدهی سلامت اکانت‌ها (`account_pool.py`):** افزودن `fail_count`، `success_streak`، `avg_gen_sec` و محاسبه `health_score` (`0..100`) با حفظ کامل اولویت‌بندی قبلی (`logged_in` → `priority` → `health_bucket` → `LRU`) + نمایش پیل سلامت در تب `اکانت‌ها`.
  6. **اصلاح سازگاری دیتابیس قدیمی (`db.py`):** افزودن ستون‌های `fail_count`، `success_streak` و `avg_gen_sec` به بلوک بازسازی `accounts_new` برای مهاجرت بی‌خطا از دیتابیس‌های بسیار قدیمی.
  7. **تست‌های جدید:** افزودن `tests/test_agent_intelligence.py` (۵ تست جامع پوشش‌دهنده هر ۴ محور).
- **تغییر قبلی (2026-12-20) — اعمال کامل ۱۷ اصلاح UX/UI، کاراکترهای خاص قسمت، ویرایش تک‌پلان و رشد ایجنت (LLM + MCP):**
  1. **گزارش تولید تصویر اکانت‌ها:** افزودن کارت گرافیکی با نوار پیشرفت، درصد سهم، آمار دوره و کل در تب `اکانت‌ها` (`SettingsModal.tsx`) و پنجره گزارش زنده (`HealthModal.tsx`).
  2. **حذف دو‌مرحله‌ای قسمت‌ها:** ساخت کامپوننت `ConfirmDeleteModal.tsx` و استفاده در سایدبار (`App.tsx`) و مدیریت قسمت‌ها (`EpisodesManager.tsx`).
  3. **ویرایش پلان در قسمت تکمیل‌شده:** افزودن `PUT /api/plans/{plan_id}` (به‌روزرسانی درجا بدون حذف تصاویر/ویدیوها + گزینه تولید مجدد) و فرم ویرایش درون‌خطی در مرحله ۳ (`Gallery.tsx`).
  4. **مشاهده آزاد بخش‌های قسمت تکمیل‌شده:** فعال‌سازی کلیک روی تمام ۵ مرحله استپر برای قسمت‌های تکمیل‌شده/شروع‌شده در `App.tsx`.
  5. **کاراکترهای خاص قسمت با تگ:** افزودن جدول `episode_characters`، اندپوینت‌های CRUD و سرو فایل در `backend/app.py`، تزریق تگ و رفرنس در `decoupage.py` و `queue.py`، و کامپوننت `EpisodeCharactersPanel.tsx` در مراحل ۱، ۲ و ۳.
  6. **رشد ایجنت با تایید تصویر (LLM و MCP):** تزریق پلان‌ها/پرامپت‌های تاییدشده در تاریخچه LLM (`decoupage.py`)، تکامل خودکار کتابچه سبک با `image_approved`/`image_rejected`، ساخت سرور استاندارد MCP در `backend/mcp_server.py` (`data/mcp_memory/project_<id>_memory.json` + ابزارهای stdio JSON-RPC) و اندپوینت `GET /api/projects/{pid}/agent_memory`.
  7. **اصلاح کارت پیش‌نمایش پروژه:** تک‌خطی ماندن آیکون ابعاد، تصویرساز و دکمه «ورود ←» در `ProjectsDashboard.tsx` و `index.css`.
  8. **بازطراحی بخش اکانت‌ها:** تغییر عنوان به `اکانت‌ها`، تاشو شدن بخش، حذف فیلترهای تکراری `همه`/`وب` و اصلاح ظاهر کارت‌ها و پیل‌های آماری.
  9. **تایید حذف اکانت:** افزودن تایید درون‌خطی (`تایید حذف`/`لغو`) قبل از حذف اکانت در `SettingsModal.tsx`.
  10. **پاک‌سازی مرحله ۱ و فرم شروع قسمت:** تغییر نام `دکوپاژ و اکسل اول` به `دکوپاژ`، `متن دکوپاژ شما` به `متن دکوپاژ`، و حذف تمام متن‌های مثال (placeholder) از کادرهای خالی.
  11. **حذف متن‌های اضافی مرحله ۲ و نام پیش‌فرض تست:** حذف توضیحات اضافی در `DecoupageEditor.tsx` و تغییر نام پیش‌فرض `quick_test` از `تست سریع مرحله 2` به `قسمت آزمایشی`.
  12. **تغییر نام جدول مرحله ۲:** `جدول ۴ ستونه دکوپاژ و پرامپت‌ها` → `جدول دکوپاژ`.
  13. **مرتب‌سازی نوار ابزار مرحله ۲:** کوتاه‌سازی برچسب دکمه‌ها و چیدمان منظم در `DecoupageEditor.tsx`.
  14. **حذف متن‌های اضافی مرحله ۳، ۴ و ۵:** حذف توضیح ترک‌های V1/V2+ در پریمیر و توضیح Video API در مرحله ۵ (`Gallery.tsx`).
  15. **جداسازی کامل مراحل ۳، ۴ و ۵:** هر مرحله اکنون نمای مستقل خودش را دارد (گالری تصاویر در ۳، تایم‌لاین پریمیر + پیش‌نمایش ریل در ۴، تولید ویدیو و مدیریت کلیپ‌ها در ۵).
  16. **پروفایل‌های کروم:** کوتاه‌سازی عنوان به `پروفایل‌های کروم` و حذف کادر جستجو.
  17. **تست‌های جدید بک‌اند:** افزودن ۳ تست در `tests/test_studio_features.py` برای کاراکترهای خاص، ویرایش امن تک‌پلان و همگام‌سازی حافظه MCP هنگام تایید تصویر.
- **تغییر قبلی (2026-12-20) — پشتیبانی از فراخوانی رفرنس‌ها با `@` در چت معمولی (بدون ساخت Project):**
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
