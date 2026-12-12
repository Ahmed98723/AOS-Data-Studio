# AOS Studio — Features Checklist
Advanced Orchestration Studio (v2.0) — مبني من الكود الفعلي (server.py, etl_engine.py, etl_transforms.py, jobs_extended.py, project_tools.py, ...).
علّم `[x]` على اللي اتختبر أو اتأكد.

---

## 1. Access & Accounts
- [x] Sign Up (username / email / password)
- [x] Login / Logout (session)
- [x] Forgot password (إرسال password recovery على الإيميل)
- [x] Account Settings: تعديل الإيميل
- [x] Account Settings: تغيير الباسورد (current / new / confirm)
- [x] عزل البيانات لكل user (connections / projects)
- [x] Dark / Light theme toggle
- [x] Health endpoint `/health`

## 2. Connections
- [x] أنواع المصادر: PostgreSQL, MySQL/MariaDB, Oracle, SQL Server, SQLite
- [x] REST API و GraphQL API كمصدر بيانات
- [x] Create / Edit / Delete connection
- [x] Test Connection
- [x] SSL option
- [x] Oracle: Service Name مع fallback لـ SID + Instant Client 19c مدمج
- [x] Browse Schemas
- [x] Browse Tables
- [x] Browse Columns + أنواع البيانات (طول / precision / scale)
- [x] تخزين الباسورد
- [x] بحث وترقيم صفحات في جدول الـ Connections

## 3. Dashboard
- [x] إحصائيات: Projects / Jobs / Connections
- [x] Get-started steps وأزرار سريعة (New connection / New project)
- [x] Guide & Help (8 أقسام: Start, Connections, Studio, Queries/Context, Mapper, Data types, Automation, FAQ)

## 4. Projects & Jobs
- [x] Create / Edit / Delete project
- [x] Create / Edit / Delete job (Source/Target connection, tables, SQL query)
- [x] Custom SQL query + context variables (`context.Full_Load`, `context.Time_Zone`)
- [x] Run context: Full Load (1) / Incremental (2) / Time Zone — قابل للتعديل لكل run
- [x] Action on Data: Insert, Insert or Update, Update, Update or Insert, Delete, SCD Type 1, SCD Type 2
- [x] Match Keys + SCD tracked columns
- [x] Commit every N rows (batch / streaming)
- [x] Data Types override (JSON)
- [x] Source Keys: كشف تكرار (keep first / keep last / fail / off)
- [x] Target Keys: لو المفتاح موجود (skip / fail / off)
- [x] Rejected rows بتتكتب في CSV
- [x] Master Job (زي tRunJob): تشغيل jobs بالترتيب أو parallel مع queue
- [x] Master Job: continue on error لكل child
- [x] Jobs table: بحث + pager

## 5. Visual ETL Studio (Canvas)
- [x] Drag & drop components + توصيل Output port بـ Input port
- [x] tDBInput (source)
- [x] tDBOutput (target)
- [x] tMap — Visual Column Mapper (Auto-Map by Name, click-to-connect, search, Clear All)
- [x] حماية الـ target schema (الأعمدة غير الموصولة مش بتتبعت)
- [x] Joins بين مصادر
- [x] Steps حوالين الـ flow: tSQLExec (SQL) و tProcedure (stored procedure / function، IN/OUT/INOUT)
- [x] توقيت الـ Steps: before / after success / after failure + stop on error
- [x] OUT params بترجع في context (`context.NAME` / `${NAME}`)
- [x] Active / Deactivate لكل component
- [x] Validation قبل ما الـ job يلمس أي database
- [x] Save & Update Job

## 6. Transform Components (22)
**Batch 1**
- [x] tFilterRow
- [x] tSortRow
- [x] tAggregateRow
- [x] tReplace
- [x] tConvertType
- [x] tFilterColumns
- [x] tMapExpr (var table + computed columns + output filter)

**Batch 2 — Shape**
- [x] tNormalize
- [x] tDenormalize
- [x] tPivot
- [x] tUnpivot
- [x] tSplitRow
- [x] tSampleRow
- [x] tUnite
- [x] tFlowMerge

**Batch 3 — Text & Quality**
- [x] tExtractRegexFields
- [x] tExtractDelimitedFields
- [x] tSchemaComplianceCheck
- [x] tFuzzyMatch (Levenshtein / Jaro-Winkler / Soundex)
- [x] tAddCRCRow (CRC32 / MD5 / SHA-1 / SHA-256)
- [x] tRowGenerator
- [x] tReplaceList

**Expression language**
- [x] `row1.col`, `Var.x`, `context.X`, `globalMap`
- [x] Java-style string methods + routines (StringHandling, TalendDate, Numeric, Relational, Mathematical, NVL, COALESCE)
- [x] Parser آمن (بدون eval)

## 7. Job Execution & Monitoring
- [x] Run job (Execute)
- [x] Stop job
- [x] Data Preview قبل التحميل
- [x] Validate job
- [x] Latest log / Logs history / Log by id
- [x] Export logs
- [x] Statistics (إحصائيات عامة)
- [x] Log file لكل job لكل يوم `<job>_<YYYYMMDD>.log` (always / on_error / off)
- [x] ETL_JOBS_LOG start/success logging في الـ target DB (procedures قابلة للتعديل)
- [x] Max concurrent jobs + FIFO queue (Settings → Job logs & parallel runs)
- [x] Log folder قابل للتغيير

## 8. Import / Export / Backup
- [x] Import Talend project (zip / Export Items / .item) → jobs + connections + contexts
- [x] Import AOS backup
- [x] Import داخل project حالي أو project جديد
- [x] Export job واحد (مع connections)
- [x] Export كل jobs في project
- [x] Export project
- [x] Backup all projects
- [x] اختيار تضمين الباسوردات في الـ export

## 9. Build, Deploy & Schedule
- [x] Build Job → zip + .bat
- [x] Build Project (كل jobs بالترتيب)
- [x] Windows Task Scheduler: Schedule daily لـ job
- [x] Windows Task Scheduler: Schedule daily لـ project
- [x] `aos_cli.py` headless runner (بدون UI / login) + `--context`, `--job`
- [x] Exit codes (0 / 1 / 2 / 3) + lock ضد التشغيل المتزامن + تدوير logs

## 10. Packaging & Deployment
- [x] Desktop app (`desktop_app.py` / pywebview) + `AOS Studio.exe` (PyInstaller)
- [x] Windows installer (Inno Setup `installer.iss`)
- [x] `run.bat` / `stop.bat` / `start_silent.vbs`
- [x] Docker / docker-compose / nginx.conf / deploy.sh (موروثة من النسخة الأولى — **لازم تتراجع**)

## 11. Tests
- [x] `test_suite.py`
- [x] `test_transforms.py`
- [x] `.pytest_cache/lastfailed` فاضي (مفيش فشل مسجّل) — بس لازم تشغّل الاختبارات فعلاً

---

## ⚠ ملاحظات من المراجعة (مش اتأكدت منها بالتشغيل)
1. **مفيش Landing page تسويقية حالياً.** أول شاشة هي Login/Sign-up بس (`index.html:742`). "Landing page" في الـ README قصدها نفس الشاشة دي.
2. الـ docs القديمة (`README.md`, `00-READ-ME-FIRST.txt`, `PROJECT_SUMMARY.md`, `API_DOCUMENTATION.md`) فيها كلام غير مطابق للكود الحالي (مثلاً Bearer token، `static/index.html`، `wsgi.py`، `START.sh`, "40+ endpoints" و"Job scheduling" الداخلي).
3. ملف `.env` موجود في الفولدر — راجع إنه مش بيتوزع مع الـ builds أو الـ installer.
4. ملفات `dist/` و `venv/` و `builds/` حجمها كبير (~677MB) ومش جزء من المصدر.
