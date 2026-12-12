# Audit + gap analysis: Projects & Jobs import / export / connections

Date: 2026-11-17. Scope: `project_tools.py`, the connection endpoints in `server.py`, and the Projects / Project-detail screens in `index.html`.
This is a delta on `AUDIT_REPORT.md` (2026-11-15), which already covers the whole code base. Nothing in it was re-opened.

## 1. What already existed (verified by reading the code and by tests)

| Capability | State before this change |
|---|---|
| Import Talend project (folder, zip, Export Items), AOS backup, workspace backup | Worked, but only inside the project-detail "Import & Export" tab |
| Export project / jobs / all jobs / all projects | Worked, same place (all projects: tab only) |
| Connections of imported jobs | Created or reused by host/port/db/user. Passwords missing for Talend. Only way to fix them was the global Connections page |
| Editing a connection | Jobs reference connections by id, so editing the record already reaches every job. No project-level view of this |

## 2. Gaps and defects found

| # | Finding | Severity | Status |
|---|---|---|---|
| G1 | Import and export were not available on the **Projects** list, only after opening a project | Gap | Fixed |
| G2 | Per-project export and "Export all" missing from the Projects list | Gap | Fixed |
| G3 | Button said "Choose Talend project folder" although AOS backups are accepted too | UX | Fixed: "Choose project folder" |
| G4 | **"Add the jobs to the current project" was silently ignored for Talend imports** (the code always created a new project). Workspace backups ignored it too | Bug | Fixed: Talend honours it; workspace backup now returns a clear error |
| G5 | After import there was no project-level way to review/update connection strings. Imported Talend connections have no password | Gap | Fixed: connections dialog opens right after an import, also reachable from the project row and the project header |
| G6 | Importing the same project twice reuses identical connections, so one connection is shared by several projects. A plain edit would change all of them | Design risk | Fixed: dialog shows "+N jobs elsewhere" and offers "Update everywhere" or "This project only" (makes a copy and repoints only this project's jobs, including join nodes and steps) |
| G7 | Imported job and master names were not made unique when added to an existing project (Talend path) | Bug | Fixed |
| G8 | Master-job children resolution when importing into a project that already holds jobs with the same Talend name could point at old jobs | Bug | Fixed: only jobs of the current import are candidates |
| G9 | `_COLUMN_CACHE` (10 min) keeps column lists of the old connection after a host change | Low | Fixed for the new endpoint (cache cleared). The generic `PUT /api/connections/<id>` still does not clear it |
| G10 | Export password choice was a checkbox visible only on one tab | UX | Fixed: asks via a confirm when started from the Projects list or header |

## 3. Open items (not changed, your decision)

- **Generic `PUT /api/connections/<id>`**: no port validation, does not clear the column cache, and refuses to save when the test fails. The new project endpoint offers "save anyway".
- **Exported backups with passwords are plain JSON inside a zip.** The checkbox/confirm defaults to asking, but a stored file is not encrypted. Option: encrypt the zip with a passphrase.
- **Talend passwords can never be imported** (Talend encrypts them). The dialog flags "password needed" per connection.
- **Imported job SQL still points at the reused connection with its stored password** (warning already exists from the earlier audit).
- No Talend import test existed before. Two flow tests were added with a minimal synthetic project. A real Talend project with tMap/joblets/contexts has **not** been run.
- `dist/AOS Studio/` and the installer are built from the old code. Rebuild with `build_desktop.bat` to ship this.
- Server on port 5000 must be restarted to load the new endpoints.

## 4. What was changed

- `project_tools.py`: `GET /api/projects/<id>/connections`, `PUT /api/projects/<id>/connections/<cid>` (scope `shared` | `project`, optional `skip_test`, blank password keeps the stored one), `_restore_talend(..., target_project)`, workspace-into-project guard.
- `index.html`: Projects page gets Import, Export all and per-row Connections / Export; project header gets Connections, Import jobs, Export project; one shared import modal; connections modal.
- `test_suite.py`: 6 new tests (usage listing, update-everywhere reaches all jobs of all projects, project-only copy repoints config nodes, blank password kept, validation, Talend import into current/new project, backup roundtrip, workspace rule). Full suite: 73 passed.

## 5. How "update the connection and all jobs follow" works

Jobs store connection **ids** (`source_connection_id`, `target_connection_id`, plus ids inside `visual_layout` nodes and `steps`). Saving a connection edits that one record, so every job using it picks up the new host/port/credentials on its next run, with nothing to rewrite. The dialog reports how many jobs now use it. "This project only" creates a copy and rewrites those ids for this project's jobs in one transaction (rolled back if the connection test fails).
