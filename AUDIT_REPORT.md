# AOS Studio — Code Audit Report
التاريخ: 2026-11-15 · النطاق: كل ملفات المصدر (`server.py`, `etl_engine.py`, `etl_steps.py`, `etl_features.py`, `etl_transforms.py`, `etl_expr.py`, `jobs_extended.py`, `project_tools.py`, `aos_cli.py`, `talend_import.py`, `desktop_app.py`, `templates.py`, `index.html`) + ملفات الـ config والـ deployment.
المنهج: قراءة فقط، من غير تعديل أي كود. 5 مراجعين بالتوازي، وأنا أفحص الـ config.

**مفتاح الثقة:**
- ✅ **تأكدت منه بنفسي** (تشغيل أو قراءة الكود المحدد).
- 🔬 **المراجع أعاد إنتاجه** بتشغيل كود تجريبي.
- 📖 **من قراءة المراجع للكود** ومش متحقق منه مستقل.

---

## ملخص تنفيذي
| الشدة | العدد التقريبي |
|---|---|
| Critical | 3 |
| High | 21 |
| Medium | 40+ |
| Low | 40+ |

**أخطر 5 حاجات، الأفضل تتصلح قبل أي توزيع للنسخة:**
1. أي حد على الشبكة يقدر ينزّل `.env` وكود البرنامج وقاعدة البيانات (فيها باسوردات الـ connections plaintext) من غير login.
2. `forgot-password` بيغيّر باسورد أي user بمجرد معرفة إيميله، وبيرجّع الباسورد الجديد في الـ response.
3. `SECRET_KEY` ثابت ومعروف، فممكن تزوير session لأي user.
4. الـ ETL بيبلع أخطاء الـ transform ويكمل التحميل على بيانات غلط ويقول SUCCESS.
5. Stored XSS من أسماء الـ connections والـ jobs اللي بتيجي من Talend/AOS import.

---

> **تحديث: C1 وC2 وC3 اتصلّحوا (2026-11-15)** وكمان H1 (SECRET_KEY). اتختبروا بـ 30 اختبار آلي (كلهم نجحوا) و`test_suite.py` الموجود (24 passed). باقي البنود لسه مفتوحة.
> - **C1:** `static_folder=None` وroute صريح لـ `/static/assets/...` بس (الـ traversal مجرَّب).
> - **C2:** الـ forgot-password بقى بيبعت link فيه token موقّع (30 دقيقة، مرة واحدة) والباسورد مش بيتغير إلا لما الـ link يتستخدم؛ الرد متطابق سواء الإيميل موجود أو لأ. فيه endpoint جديد `/api/auth/reset-password` وفورم في الـ UI. من غير SMTP بيتكتب الـ link في log السيرفر بس.
> - **C3:** `datatype` بقى `@login_required` مع فحص ملكية وallow-list لـ `data_action`.
> - **H1:** لو `SECRET_KEY` مش متظبط (أو placeholder) بيتولد مفتاح عشوائي ويتخزن في `instance/.secret_key` (أو `%APPDATA%\\AOS ETL Studio`).

> **تحديث 2: اتصلّحت معظم الـ High (2026-11-15)**. اتختبروا بـ 31 اختبار جديد + 30 سابق + `test_suite.py` و`test_transforms.py` (67 passed).
>
> | اتصلّح | الكيفية |
> |---|---|
> | H3 | باسوردات الـ connections مشفّرة (Fernet) في الـ DB بشكل شفاف. المفتاح في `instance/.db_key` أو `AOS_DB_KEY`. القديم plaintext بيتشفّر عند أول تشغيل. |
> | H5 | الـ job create/update بيرفض connections مش بتاعتك (source/target/steps/joins). الـ execute والـ export والـ build مفلترة بـ `user_id`. |
> | H6 | أسماء الـ project/jobs في الـ `.bat` اتنضّفت من الـ newline والـ metacharacters. |
> | H7/H17 | الـ logs والـ latest-log والـ statistics بتفحص الملكية. الـ NameError اتصلّح. CSV export بـ quoting سليم. |
> | H8/H9 | `esc()` على كل قيم الـ innerHTML/`<option>` المذكورة، ومعرّفات الـ nodes والأعمدة بقت `data-*` بدل inline strings. |
> | H10 | cookies بـ HttpOnly وSameSite=Lax + رفض أي POST/PUT/DELETE على `/api` بـ Origin غريب. |
> | H11 | خطأ الـ transform بيفشّل الـ job بدل ما يحمّل بيانات غلط. `contains` حرفي ومحصّن ضد NaN. |
> | H12 | صفوف الـ source اللي مفتاحها NULL بتتخطى في delete/update/SCD مع warning. |
> | H13/H14 | تعطيل triggers وتجاهل الـ conflicts في Postgres بقى opt-in بـ `AOS_PG_LENIENT_LOAD=1`، وبـ `SET LOCAL` وsavepoint لما يتفعّل. |
> | H15 | مقارنة SCD2 بتطبّع Decimal/float/int والمسافات والـ timezone. |
> | H16 | الـ schedule بيتخزن فعلاً. |
> | H18/H20 | نص → int بدقة كاملة (ids > 2^53) و`"3.7"` بيتبلّغ bad؛ `inf` مبقاش بيكسر. **ملحوظة:** float → int بيقصّ الكسر **عن قصد** (زي Talend، والاختبار الموجود بيثبّته). |
> | H21 | فورم الـ job بيدمج مع الـ config المحفوظ بدل ما يستبدله. |
>
> **متأجّل عن قصد:**
> - **H2** (مسار sqlite حر): تقييده بيكسر استخدام SQLite كـ source/target. محتاج قرار: allow-list لفولدر بيانات؟
> - **H4** (الـ runtime settings العامة): محتاج مفهوم "admin" مش موجود في الـ model.
> - **H19** (أعمدة int فيها NULL بتبقى `"5.0"` وبتأثر على CRC): الإصلاح الصحيح إن الـ extract يحافظ على `Int64`، وده تغيير أوسع.
> - **غير مفحوص بالتشغيل:** الـ UI الكامل (designer والـ mapper بـ login)، والـ jobs على Oracle/Postgres/MySQL فعلياً.

> **تحديث 3: اتصلّحت أغلب الـ Medium المهمة (2026-11-15)**. 32 اختبار جديد، وكل الاختبارات السابقة لسه ناجحة (67 + 30 + 31).
>
> | اتصلّح | الكيفية |
> |---|---|
> | الـ auth | تسجيل بتحقق (username/email/password ≥ 8)، وتعامل مع التسجيل المتزامن، وحد للمحاولات: 10 فاشلة/5 دقايق على الـ login لكل (IP+مستخدم)، 5/10 دقايق لـ forgot-password، 20/ساعة للتسجيل. تغيير الإيميل بقى يحتاج الباسورد الحالي. |
> | الشبكة | السيرفر بيشتغل على `127.0.0.1` افتراضياً (`HOST=0.0.0.0` علشان الشبكة)، والـ debugger مش بيشتغل أبداً على عنوان غير محلي. حد لحجم الـ upload 256MB. |
> | MySQL SSL | الـ flag كان معطَّل في الحالتين، وبقى بيشتغل فعلاً (في الـ connect وفي الـ engine، وكمان Postgres). username بقى URL-encoded. |
> | الـ API sources | الـ token مبيتبعتش لـ host تاني، ولا redirects، ولا عناوين cloud-metadata، والـ response محدود بـ 100MB. |
> | الـ engine | قيم الـ context اللي فيها `\\` بتتحط حرفياً. اللوج بيكتب أسماء الـ context وOUT فقط مش القيم. حفظ الـ settings ذري وتحت lock. ملف الـ rejected بيتحمي من تغيّر الأعمدة ومن `kind` فيه `..`. |
> | الاستيراد | حد لعدد وحجم محتوى الـ zip (zip bomb)، ورفض أي XML فيه `DOCTYPE`/`ENTITY`، وتحذير لما job مستورد يستخدم connection محفوظ بباسورد، واسم الـ scheduled task بيحتوي على id المشروع. الـ zip-slip check بقى `is_relative_to`. |
> | الـ transforms | ملف الـ reject بيحتفظ بالقيمة الأصلية، وcount سالب في tSampleRow، وحد 2000 عمود في tPivot، وحد للـ `SPACE`/`STR`، والـ `validate_pipeline` ما بيكسرش على settings غريبة. |
> | الـ UI | أي 401 بيرجّع للـ login (مع تنظيف الـ designer والـ modals والـ caches)، ومنع الحفظ المزدوج، وRun مبيشغّلش النسخة القديمة لو الحفظ فشل، والـ properties form بتفضل تعدّل نفس الـ object، ورفض ربط عمود source بأكتر من target، ونسخ الـ backup من غير باسوردات افتراضياً. |
>
> **لسه مفتوح من الـ Medium (بقرار):** SSRF على اتصالات الـ DB (حجب الـ IPs الخاصة هيكسر الأداة لأن الـ DBs عادةً داخلية)، تعميم رسائل الخطأ (المستخدم محتاج تفاصيل الاتصال)، التحميل batches غير ذري، الـ streaming وحدود الذاكرة، ReDoS، الأعمدة المكررة، دقة Decimal في tAggregate/tPivot، `/` بين ints، حذف job أثناء تشغيله، `_COLUMN_CACHE`، وقيم Oracle schema الافتراضي. باقي الـ Low كما هو.

## 1. Critical

| # | الموقع | المشكلة | الحالة |
|---|---|---|---|
| C1 | `server.py:61` | `static_folder=APP_DIR` مع `static_url_path='/static'` بيقدّم فولدر التطبيق كله. الاختبار رجّع **200** على `/static/.env` و`/static/server.py` و`/static/etl_engine.py` و`/static/instance/aos_etl.db` (155KB). السيرفر بيشتغل على `0.0.0.0` (`server.py:1445`). **Fix:** فولدر `static/` مخصص (assets فقط) و`index.html` بـ route صريح، وقاعدة البيانات والـ `.env` برّه الشجرة. | ✅ |
| C2 | `server.py:573-609` | `forgot-password` بيستبدل الباسورد فوراً من غير token تأكيد. لو الـ SMTP مش مظبوط (وده الوضع الحالي) أو فشل، الباسورد الجديد بيرجع في JSON. كمان الـ 404 بيكشف أي إيميلات مسجلة. **Fix:** token لمرة واحدة بصلاحية قصيرة على الإيميل، ورد عام. | ✅ |
| C3 | `server.py:1388-1412` | `/api/jobs/<id>/datatype` (GET/POST) من غير `@login_required` ولا فحص ملكية. أي حد معاه job id يقرأ أو يغيّر `data_action` (مثلاً لـ `delete`). | ✅ |

## 2. High

### Security
- **H1 `server.py:62`**: `SECRET_KEY` افتراضي ثابت (`aos-etl-studio-secret-key-2024`). الـ `.env` الحالي فيه قيمة placeholder، والـ `.env` نفسه متاح عبر C1. تزوير session cookie ممكن. ✅ (الكود) 📖 (التأثير)
- **H2 `server.py:172-173, 268-279`**: نوع sqlite بيسمح لأي مستخدم مسجّل يحدد أي مسار ملف على السيرفر، وممكن يشاور على قاعدة بيانات التطبيق نفسها. 📖
- **H3 `server.py:347, 719`**: باسوردات الـ connections مخزنة plaintext في الـ DB. 📖
- **H4 `server.py:1321-1339`**: الـ runtime settings (مسار اللوج وحد التوازي) عامة لكل المستخدمين، وأي user مسجّل يقدر يكتبها. 📖
- **H5 `server.py:1246, 1285`**: الـ job بتقبل `source/target_connection_id` من غير فحص إنها ملك المستخدم، فتشتغل بباسورد user تاني. كمان `jobs_extended.py:456,519` و`project_tools.py:140-151,399,585` (الـ export/build/execute من غير فلتر `user_id`) → **تسريب credentials**. 📖
- **H6 `project_tools.py:611-616, 639`**: **Batch-file injection**: اسم الـ project والـ jobs بيتكتب خام في `REM` داخل `.bat`. اسم فيه `\n` (من Talend zip مصطنع) ينفّذ أمر على السيرفر عبر Task Scheduler. **Fix:** شيل الأسماء أو نظّف control chars. 📖
- **H7 `jobs_extended.py:556-577, 740-777`**: الـ logs و`/statistics` من غير owner check، فبتكشف logs وإحصائيات مستخدمين تانيين. 📖
- **H8 `index.html:2862, 3575, 4948, 4524-4526, 4571`**: **Stored XSS** من `c.name` و`jobName` و`err.error` بـ `innerHTML`/`<option>` من غير `esc()`. الاستيراد من Talend أو AOS backup يزرعها. ✅ (أسطر 2862 و3575)
- **H9 `index.html:4612-4692`**: XSS وكسر الـ handlers من أسماء الأعمدة في الـ column mapper (أي عمود فيه `'`). 📖
- **H10 `index.html` (CSRF)**: مفيش CSRF token وSameSite مش متظبط في `server.py` (إعدادات `SESSION_COOKIE_*` في `.env` **مش بتتقرأ أصلاً**). ✅ (غياب الإعدادات)

### Correctness / Data
- **H11 `etl_engine.py:1018-1067`**: `_transform_basic` بيبلع أي exception ويرجّع الـ DataFrame نصف متعدّل → الـ job يحمّل بيانات غلط ويقول SUCCESS. كمان `str.contains` بيعامل القيمة كـ regex وبيفشل مع NaN. ✅
- **H12 `etl_engine.py:691-720`**: `delete`/`update` بمفتاح NULL بيتحول لـ `key IS NULL`، يعني صف source فاضي المفتاح **يمسح كل صفوف الـ target اللي مفتاحها NULL**. 📖
- **H13 `etl_engine.py:530-598`**: `SET session_replication_role='replica'` (a) بيفشل لغير الـ superuser ويكسر الـ transaction، (b) للـ superuser بيعطّل الـ triggers والـ FK على الـ connection المشترك بعدها. ✅ (الوجود) 📖 (التأثير)
- **H14 `etl_engine.py:540, 595, 670`**: `on_conflict_do_nothing` في كل Postgres insert بيرمي الصفوف المتعارضة بصمت والـ job يرجّع `len(df)` كأنها اتحمّلت. ✅ (الوجود)
- **H15 `etl_engine.py:722`**: SCD Type 2 بيقارن قيم خام (Decimal/float وCHAR padding)، فكل run غالباً بيقفل ويفتح نسخة جديدة لكل صف. 📖
- **H16 `jobs_extended.py:664`**: حفظ الـ schedule **مش بيتخزن**: `job.config` عمود `db.JSON` عادي من غير `MutableDict`/`flag_modified`، والـ endpoint بيقول "Schedule saved". ✅
- **H17 `jobs_extended.py:744-757`**: `/api/jobs/statistics` بيفشل دايماً بـ NameError لأن `db` مش مستورد. ✅
- **H18 `etl_transforms.py:497-512, 1169`**: `convert_series` لـ int بيقصّ الكسور بصمت (`1.7→1`) فـ `on_error: fail/reject` ما بتشتغلش، وأرقام كبيرة (>2^53) بتتخرّب. 🔬
- **H19 `etl_expr.py:62-67`**: أعمدة int فيها NULL بتتحول لـ `"5.0"`، وده بيخلي **CRC/MD5 مش ثابت** بين الـ batches. 🔬
- **H20 `etl_expr.py:62-67`**: `to_jstr(inf)` بيرمي OverflowError فـ tConvertType/tReplace/tFilterRow/CRC بتفشل. 🔬
- **H21 `index.html:2972-2993`**: حفظ الـ job من الفورم بيستبدل الـ config كله، فالـ jobs اللي مفيهاش `visual_layout` بتفقد `column_mapping` و`steps` و`transform_pipeline`. 📖

## 3. Medium (مختصر)

**Security / Ops**
- SSRF وport scanning عبر Test Connection وREST/GraphQL، والأخطاء الخام بترجع للـ client (`server.py:733-745, 1345`; `etl_engine.py:326-342`).
- تسجيل مفتوح بدون rate limit أو password policy، وتغيير الإيميل بدون الباسورد الحالي (`server.py:466-638`).
- SQL injection محدود (المستخدم أصلاً بيشغّل SQL بتاعه): `table_name` و`limit` في data-preview و`context` بيتحقن نص خام (`server.py:994-1023`; `jobs_extended.py:711`; `etl_engine.py:99-135`; `etl_steps.py:243`).
- `app.run(host='0.0.0.0')` وdebug مع `FLASK_ENV=development` (`server.py:1445`).
- باسوردات plaintext في الـ build packages والـ exports (الافتراضي مفعّل) ومفيش حذف لها (`project_tools.py:598-607, 427`).
- أسرار في اللوج: كل الـ context وأحياناً URL فيه `api_key` (`etl_engine.py:950, 1380`).
- `file_log.dir` من الـ job config بيكتب في أي مسار (`etl_features.py:110-130`).
- حدود الأرشيف: مفيش `MAX_CONTENT_LENGTH` أو حماية zip bomb، وXML من غير `defusedxml` (`project_tools.py:301-336`; `talend_import.py`).
- Talend import بيربط SQL مستورد بـ connection محفوظة بباسورد من غير تحذير.
- Task Scheduler: أسماء بتتصادم بين مشاريع ومستخدمين (`project_tools.py:631-725`).

**Data / Engine**
- `get_sqlalchemy_engine` بيتجاهل SSL ودعم Oracle SID، وما بيعملش URL-encode لاسم المستخدم (`etl_engine.py:263-294`).
- `resolve_context_variables`: الـ backslash في القيمة بيتفسّر، والمتغير غير المعروف بيتحول لـ `0` بصمت (فيتحول incremental لـ full reload) (`etl_engine.py:96-147`).
- التحميل على batches غير ذري وغير idempotent، و`TRUNCATE` الـ before-step بيتأكد لوحده.
- ملف الـ rejected بيتكتب بعد حذف الصفوف، ومن غير lock، وبـ header مختلف في نفس اليوم (`etl_engine.py:1088`; `etl_features.py:167`).
- الـ streaming مش بيحدّ الذاكرة فعلاً على Postgres/MySQL (client-side cursor).
- ETL_JOBS_LOG bridge بيرجع لتاريخ 1970 بصمت لو فشل، فيتحول incremental لـ full (`etl_engine.py:921-948`).
- `save_settings` غير ذري، وقراءة ملف نصف مكتوب بترجع للافتراضي (`max_concurrent=0` = بلا حد).
- CLI: schema بيتحط `public` لكل الأنواع (بيكسر Oracle في الـ packages)، والـ lock مش atomic وبيفضل بعد الـ kill (`aos_cli.py:75-107`).
- Desktop: مفيش single-instance، والنسخة التانية بتعلّم الـ runs الشغالة FAILED (`desktop_app.py`).
- مفيش حماية من تشغيل نفس الـ job مرتين، وفيه race في Stop (`jobs_extended.py:27-146, 540-607`).
- `_method` في الـ expressions بيرمي TypeError خام مع NULL، و`/` بين ints بيرجّع float عكس Java.

**Transforms**
- `reject` في tConvertType بيحفظ القيمة بعد التحويل مش الأصلية.
- tAggregate/tPivot بيحوّل Decimal لـ float (دقة فلوس)، وtAggregate على frame فاضي بدون group-by بيرجّع 0 صفوف.
- مفيش حد لعدد قيم tPivot، وtRowGenerator يسمح بـ5 مليون صف و`SPACE(10**12)` يوقع الـ process.
- ReDoS: كل الـ regex من غير timeout.
- `tSampleRow` يقبل count سالب، وtUnpivot مع `drop_nulls` بيرتب غلط.
- الأعمدة المكررة أو المتصادمة بالحالة غير معالجة في أغلب الـ components.
- `validate_pipeline` فيه ثغرات (RecursionError وAttributeError وفحوصات ناقصة).

**Frontend**
- تعديلات الفورم بتضيع بعد Save بسبب `ensurePipeConfig` اللي بيستبدل الـ object (`index.html:5500-5670`).
- one-to-many في الـ mapping بيُسقط بصمت، والـ polling بيلف للأبد عند 401، ومفيش تعامل مع انتهاء الـ session.
- Logout بيسيب الـ designer والـ modals مفتوحين بالبيانات في الذاكرة.
- Run بعد Save فاشل بيشغّل النسخة القديمة، وأول source/target بس هو اللي بيتكوّمبايل.
- double-click على Save بيعمل job مكرر.

## 4. Low (مختصر)
- Connections غير مقفولة في `finally` (`server.py:203-282, 938-1028`).
- Oracle schema الافتراضي `public` (غلط)، وSQL Server/Snowflake معلنين لكن بيرموا 500 في الـ schema listing، وMySQL SSL flag محتمل يكون معكوس (`server.py:156`).
- `_COLUMN_CACHE` بلا حد وبلا invalidation، وحذف job أثناء التشغيل.
- `completed_at/duration` دايماً `None` في نتيجة الـ ETLJob (`etl_engine.py:1481-1510`).
- `from server import` بيعمل نسخة ثانية من `db` لو التشغيل `python server.py`، ومفيش `rollback` في مسار الخطأ.
- CSV export بدون quoting وبثغرة formula injection (`jobs_extended.py:795`).
- `runJob` معرّفة مرتين في `index.html` (3348 و4922)، الأولى كود ميت. ✅
- `apply_template` بتعمل shallow copy، والـ `templates.py` مش مستخدم أصلاً.
- docstring في `server.py` سطر 3 بيقول "No-Auth Studio Mode" (قديم ومضلل).
- CRC بيحمل التباس (`x|y,z` = `x,y|z`)، وNULL = '' افتراضياً.

---

## 5. Config & Deployment (فحصي المباشر)

| الملف | الملاحظة |
|---|---|
| `.env` = `.env.example` | الملفين **متطابقين بايت ببايت**، والـ `.env` فيه placeholders (`SECRET_KEY=you…`, `MAIL_USERNAME=you…`). مفيش أسرار حقيقية فيه حالياً، لكنه متاح عبر C1. ✅ |
| `.env` | إعدادات `SESSION_COOKIE_*` و`SECURE_COOKIES` و`CORS_ORIGINS` و`API_RATE_LIMIT` و`MAX_JOB_DURATION` و`MAX_ROWS_PER_OPERATION` و`ENABLE_*` **مش بتتقرأ في `server.py`** (الـ CORS مكتوب hardcoded). الإعداد يوحي بحماية مش موجودة. ✅ |
| `Dockerfile` / `docker-compose.yml` | باسوردات افتراضية (`change_this_password`)، وبورت Postgres `5432` مكشوف، و`SECRET_KEY` بقيمة افتراضية. مفيش `.dockerignore` فـ `COPY . .` هيحط `.env` و`venv/` و`dist/` و`aos_etl.db` في الـ image. ✅ |
| gunicorn بـ 4 workers | الـ RunQueue وحالة الـ stop في الذاكرة (per-process)، فهتتكسر مع أكتر من worker. 📖 |
| `requirements.txt` | إصدارات قديمة مثبتة (`Flask 3.0.0` و`Werkzeug 3.0.1` و`gunicorn 21.2.0`) عليها ثغرات معروفة. الـ Dockerfile مفيهوش Oracle Instant Client. راجع الإصدارات بـ `pip-audit`. 📖 |
| `.gitignore` | مش موجود. المشروع مش git repo حالياً. ✅ |
| `installer.iss` | مستثني `builds\*` و`logs\*` و`*.db` (كويس). بس `dist\AOS Studio\` ممكن يحمل `.env` لو اتضاف في الـ spec (حالياً مش مضاف). ✅ |
| `.pytest_cache/lastfailed` | `{}`، يعني مفيش فشل مسجّل. الاختبارات نفسها **ما اتشغلتش في الـ audit**. ✅ |
| `dist/` `venv/` `builds/` | حوالي 677MB في فولدر المصدر. |

## 6. نقاط سليمة (مراجَعة وما لقيناش فيها مشكلة)
- الـ IDOR على connections وprojects وjobs في `server.py` مضبوط بـ `user_id` (فيما عدا C3 وH5).
- مفيش `eval`/`exec`/`pickle`، والـ expression evaluator **مفيش فيه sandbox escape**: dispatch من جداول ثابتة، ومفيش `getattr` أو dunder.
- `eval_java` في `talend_import.py` هو parser نصي مش تنفيذ كود.
- أسماء ملفات الـ build بتتعمل slug، و`schtasks` بيتنادى بقائمة arguments (مفيش shell).
- `apply_dataframe_action` بيستخدم bound parameters وreflection، ورافض delete/update/SCD من غير keys.
- RunQueue FIFO/cancel سليم، والتعامل مع STOPPED مقابل FAILED متسق.
- تعليم الأعمدة مفيش فيه duplicate ids أو leaks في `localStorage`.
- كل الـ streaming flags في `COMPONENTS` صح (مفيش component متعلّم غلط).

## 7. اللي مش متغطي في الـ audit
- لا تشغيل فعلي للـ jobs على قواعد بيانات حقيقية (Oracle/Postgres/MySQL).
- لا تشغيل لـ `test_suite.py` و`test_transforms.py`.
- `nginx.conf` و`deploy.sh` و`init-db.sql` و`Makefile` ما اتراجعوش بالتفصيل.
- `Dashboard.jsx` (ملف React موروث) ما اتراجعش.
- معظم نتائج الـ High اللي علامتها 📖 محتاجة إعادة إنتاج قبل ما تتصلّح.

## 8. ترتيب الإصلاح المقترح
1. **فوراً:** C1 (static folder) ثم C2 (forgot-password) ثم C3 (`datatype`) ثم H1 (SECRET_KEY عشوائي يتخزن أول تشغيل).
2. **قبل أي مستخدم تاني:** H5 وH7 وH6 (ملكية الـ connections والـ logs وتنظيف أسماء الـ `.bat`)، وH8 وH9 (`esc()` في كل `innerHTML`).
3. **سلامة البيانات:** H11 (متبلعش الأخطاء) وH12 وH14 وH13 وH18 وH19.
4. **أعطال ظاهرة:** H16 (schedule) وH17 (statistics) وH21 (الـ config).
5. **ثم** الـ Medium: التشفير والـ rate limit وSSRF والحدود على الموارد.
