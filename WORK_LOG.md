# SEO Module Work Log

Purpose: track changes made in this workspace for cross-PC integration.

## 2026-11-29

- **[log-start]** Started local work log at user request. From this point, record all add/change/remove actions in this file.

- **[2026-11-29 18:44:29 +05:30] [git]** Stage/commit/push workspace changes to origin/seo-checker (user confirmed; excluding secrets/ignored files; .env ignored).

- **[2026-11-30 15:43:07 ] [add/change] Weekly Reports feature (SEO Report module)**
  - Added `SeoReportWeeklyReport` model in `app/models.py`
  - Added migration `alembic/versions/d6e7f8a9b0c1_add_seo_report_weekly_reports.py` and applied `alembic upgrade head`
  - Added routes in `app/routes/seo_reports.py`: list/new/edit/delete/prefill/export.docx/whatsapp JSON
  - Added service `app/services/weekly_report.py` for WhatsApp text + DOCX generation
  - Added templates `app/templates/seo_reports/weekly_reports.html`, `app/templates/seo_reports/weekly_report_form.html`
  - Added JS `app/static/js/seo-weekly-reports.js` (dynamic rows, prefill, WhatsApp preview/copy)
  - Added nav link in `app/templates/base.html` (SEO report > Weekly Reports)
  - Prefill sources: sitemap/pages counts from `SeoReportProjectPage`, off-page from latest `SeoReportDabl`

- **[2026-11-30 16:01:37 ] [change] Weekly Reports UX updates**
  - Prefill endpoint now async; syncs sitemap/pages if missing or `sync=1`; returns overview using Page Count Details groups (`source` labels) like Total Pages/Blogs/Pages/Service Areas/Case Studies/Careers
  - Prefill button shows loading state ("Syncing sitemap...") and uses Sync & Prefill icon
  - Added autosave endpoint `/seo-reports/weekly-reports/autosave`; form autosaves draft on change debounce and pagehide/sendBeacon; creates draft and updates URL to edit
  - Copy WhatsApp now uses icon toggle + toast feedback; list actions use icon buttons

- **[2026-11-30 16:24:36 ] [change/add] Team member leave system overhaul**
  - `SeoReportTeamMemberLeave`: added `start_date,end_date,reason,duration_days`, kept legacy `date` nullable; migration `e7f8a9b0c1d2_add_team_member_leave_range_reason_duration.py` applied
  - Leave types now support planned/sick/half_day/absent/other; Other requires reason/notes
  - Duration supports days/hours (hours normalized to 8-hour day, e.g. 2.5h=0.3125 day); summaries use sum(duration_days)
  - Member effective status computed from leave records covering today (no manual active reset needed for sick/planned end)
  - Updated routes: leave create/edit/list/export/all-leaves with range overlap, duration, reason
  - Updated templates: team_members, team_member_leaves, team_member_leaves_all; JS modal handling in seo-reports.js (v61)

- **[2026-11-30 16:30:22 ] [data] Inserted team member leave records (user confirmed, skip duplicates)**
  - Added 13 records, 0 skipped: Midhun (2), Aslam (4), Vijayalakhsmi (4), Joyel (3)
  - Types used: other/half_day/absent/planned; durations include 0.3125 day for 2.5 hours

- **[2026-11-30 16:43:39 ] [change] Leave metrics: only planned/sick/absent count as Leave Days; half_day/other count as Other Days (routes/templates/export).

- **[2026-11-30 16:48:44 ] [change] Weekly report sitemap sync runs in background thread; continues if user leaves page. JS polls while on page (v3).

- **[2026-11-30 16:50:08 ] [change] Topbar back button: weekly report detail/new/edit now returns to /seo-reports/weekly-reports (app.js).

- **[2026-11-30 16:55:20 ] [change] Weekly report: removed Project Status field from form/JS/service; explicit Save sets status=Saved, autosave sets status=Draft; list shows Draft/Saved badge; JS v4.

- **[2026-11-30 16:57:40 ] [change] Weekly reports list: removed Filter button; added search + date from/to filters with auto-apply (js-auto-filter); route supports q/date_from/date_to; JS v5.

- **[2026-11-30 17:00:48 ] [fix] Global loading overlay: hide on pageshow/pagehide to prevent stuck loading after back/bfcache navigation (app.js).

- **[2026-11-30 17:06:27 ] [fix] Weekly report: Back to Weekly Reports no longer adds project filter; explicit save suppresses autosave beacon so status stays Saved; init lastSaved to prevent initial autosave downgrade; JS v7.

- **[2026-11-30 17:11:41 ] [fix] Weekly report delete redirect no longer auto-filters by project_id; redirects to /seo-reports/weekly-reports.

- **[2026-11-30 17:17:58 ] [fix] Confirm dialog capture+loading defaultPrevented guard to prevent stuck overlay on cancel (app.js). Weekly reports filter: single date instead of from/to.

- **[2026-11-30 17:25:46 ] [fix] Weekly report save status race: abort in-flight autosave on explicit save, ignore stale autosave response, server-side guard to avoid downgrading recently-saved report; JS v9.
