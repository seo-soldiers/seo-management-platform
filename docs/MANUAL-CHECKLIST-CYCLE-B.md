# Cycle B manual checklist (sample dataset)

Use this checklist against the local sample dataset before signing off Cycle B.
It covers the publisher template/edit workflow, admin locks and audits, visibility
permissions, and the existing approvals/payments/exports/Trash flows.

Record the result of every step (Pass / Fail / Note). Attach screenshots for any
failure.

---

## 0. Preparation

- [ ] Start the app: `.\scripts\run-dev.ps1`
- [ ] Open <http://127.0.0.1:8000> and confirm the login page loads.
- [ ] Back up the local database before testing:
      copy `data/backlinks.db` to `data/backups/manual-cycle-b-<date>.db`.
- [ ] Confirm the sample data exists: one project (`KV Cleaning`), one publisher
      account assigned to it, one draft submission with planned rows.
- [ ] Sign in as the administrator and confirm the sidebar shows **All projects**
      in the project switcher.
- [ ] Switch the sidebar to **All projects** and confirm the list screens respond
      normally: `/submissions`, `/pages`, `/placements`, `/backlink-checker`,
      `/crawler`, `/schedules` and report/download endpoints. A filter bar change
      on a screen with a project dropdown must also apply without a
      `Filter request failed (422)` alert.

The documented passwords may not match the local database. If sign-in fails,
reset a password with
`.\.venv\Scripts\python.exe -m app.cli set-password --username <name>`
and restore the hash afterwards if the dataset must stay unchanged.

---

## 1. Admin: visibility and permissions

- [ ] Open **Users → Visibility & permissions**
      (`/settings/permissions`). All toggles render with the documented defaults:
      projects, pages, coverage, recrawls, payments, exports **on**; publisher
      pages nav and crawler **off**.
- [ ] Turn **Coverage** and **Downloads and exports** off and save.
- [ ] Confirm the success message appears (no "Filter response was incomplete"
      alert) and the toggles stay off after reload.
- [ ] Open **Settings → audit** (or inspect `audit_events`) and confirm a
      `permissions.updated` event lists the new publisher values.
- [ ] Sign in (or switch) as the publisher:
  - [ ] `/coverage` returns 403.
  - [ ] `/submissions/<id>/template.xlsx` returns 403.
  - [ ] `/payments` still works if payments stayed on.
- [ ] Return to the admin permissions page and press **Reset to defaults**.
  Confirm `role_permissions` is empty (defaults apply again) and exports/coverage
  work for the publisher.
- [ ] Repeat with **Assigned website pages** off: the publisher's `/pages` returns
      403 while `/dashboard` still loads.

---

## 2. Publisher: scoped dashboard and navigation

- [ ] Sign in as the publisher.
- [ ] The project switcher shows only assigned projects and **no All projects**
      option.
- [ ] Deadlines, submissions, payments and dashboard metrics only reference the
      publisher's own project/work.
- [ ] The sidebar shows **Website pages** only when the admin enabled the
      publisher pages-nav permission.
- [ ] Open `/coverage` after re-enabling it: only pages reached through the
      publisher's own submissions appear (no unassigned target rows).
- [ ] If coverage is enabled, confirm the totals do not include unassigned pages.

---

## 3. Publisher: pre-filled template round trip

- [ ] Open the draft submission (`/submissions/<id>`).
- [ ] The **Fill this draft from a spreadsheet** card is visible with a
      **Download template** link and an import form.
- [ ] Download the template. It contains one row per planned link and the columns
      **Target URL, Keyword, Page Label, Source URL, Anchor Text, Notes**;
      Target URL and Keyword are pre-filled.
- [ ] Fill Source URL, Anchor Text and Notes for two or three rows only.
- [ ] Upload the filled template. Confirm:
  - [ ] the page reports updated rows and no new submission was created;
  - [ ] the submission count is unchanged;
  - [ ] the filled rows show the source URL, anchor and notes;
  - [ ] untouched rows remain untouched;
  - [ ] `verification_status` stays at **Pending Verification** for edited rows.
- [ ] Upload the same template with a Target URL or Keyword changed on one row.
      Confirm that row is rejected with a clear message and the other rows still
      update.
- [ ] Remove the source URL from one row in the template and upload again.
      Confirm the app does not wipe an existing value unless that is the documented
      behaviour (blank cell = leave unchanged).

---

## 4. Publisher: inline row editing

- [ ] On the draft, edit a row's Source URL and Anchor Text, then **Save row**.
      Confirm the values persist and the page stays on the submission.
- [ ] Confirm the row form posts to `/submissions/<id>/rows/<placement_id>`, not
      the old `/placements/<id>/correct` endpoint, for a draft.
- [ ] Clear the source URL on one planned row and use **Remove unfilled row**.
      Confirm the row disappears (or is marked removed) and the submission still
      contains the remaining rows.
- [ ] Confirm a row that already has a source URL cannot be removed with the
      unfilled-row action without a warning.

---

## 5. Publisher: submit locks the draft

- [ ] Press **Submit draft for checking**.
- [ ] Confirm the submission moves to **Checking** / **Under review** and the edit
      badge changes to **Locked**.
- [ ] Confirm row editing, template download/import and remove actions are no
      longer offered (or are rejected server-side).
- [ ] Attempt a direct POST to a row update URL and confirm it is refused with a
      clear message, not a 500.

---

## 6. Admin: review, approve and return

- [ ] Sign in as the admin and open the submitted record.
- [ ] The record shows **Locked** and the admin edit controls are unavailable until
      an explicit allow-edit is granted.
- [ ] Press **Approve payable links**. Confirm:
  - [ ] the submission becomes approved;
  - [ ] a payout is created (or updated) for the approved count;
  - [ ] approved rows cannot be edited or imported over;
  - [ ] the publisher sees the approved status and payment.
- [ ] On a second submission, press **Return for correction** with a reason.
      Confirm:
  - [ ] the submission becomes returned and editable for the publisher;
  - [ ] the admin reason appears to the publisher;
  - [ ] the audit event includes the reason.

---

## 7. Admin: allow edit / end edit audit

- [ ] On a locked (review) submission press **Allow editing** with a reason.
- [ ] Confirm the state badge changes to **Edit authorised**, the reason and actor
      are recorded, and the publisher can now edit rows while the record remains
      under review.
- [ ] As the publisher, make a small edit and save it. Confirm the save works.
- [ ] As the admin, press **End editing**. Confirm the record returns to
      **Locked** and the publisher can no longer edit.
- [ ] Confirm audit events exist for `allow-edit` and `end-edit` with who, when
      and why.
- [ ] Confirm an approved/paid row stays immutable even while a submission is
      edit-authorised.

---

## 8. Admin: project-scoped page management

- [ ] Open the project detail/edit screen. The shared page table supports search,
      select-all, multi-select delete and per-row **Edit**/**Delete**.
- [ ] Search narrows rows live without a page reload and keeps the query in the URL.
- [ ] Edit a page URL and confirm:
  - [ ] the change saves inline;
  - [ ] a page with verified/submitted/paid links is blocked from URL replacement
        with a clear message;
  - [ ] a page with only planned links updates those links.
- [ ] Delete a page that has only planned (unverified) links. Confirm the page and its
      planned links move to **Trash** together.
- [ ] Restore from **Trash**. Confirm the page and its planned links return together.
- [ ] Delete a page that has verified/submitted/paid links. Confirm the page moves to
      **Trash**, while that link stays active with its stored URL/history.
- [ ] Import a page batch, then undo it. Confirm the batch and its pages move to
      **Trash** and restore together.
- [ ] Attempt to delete a batch with a submitted or paid link and confirm it is
      blocked until the link is resolved.

---

## 9. Existing flows regression

- [ ] Filters: typing filters live, dropdowns apply immediately, Enter applies,
      chips remove individually, **Esc** clears the bar, URL reflects the filters,
      and a copied URL reproduces the view.
- [ ] Pagination keeps filters and selections.
- [ ] **Select all matching** selects across pages and shows both counts.
- [ ] Submission CSV export downloads and opens; formula-injection prefixes are
      present for cells starting with `=`, `+`, `-`, `@`.
- [ ] Payment CSV export downloads; admin can mark a payout paid; publisher sees
      the paid total.
- [ ] Approve → payout → mark paid still works end to end.
- [ ] Trash restore/purge still works for a project, page, submission, backlink and
      payout.
- [ ] CSRF: submitting a form without a token is rejected.
- [ ] Role isolation: publisher gets 403 for admin-only URLs (`/users`,
      `/imports`, `/settings/permissions`, `/trash`, `/payouts`).
- [ ] Login/logout still works, and an inactive user cannot sign in.

---

## 10. Final checks

- [ ] `.\.venv\Scripts\python.exe -m pytest -q` → all tests pass.
- [ ] `.\.venv\Scripts\python.exe -m pyflakes app tests` → clean.
- [ ] `node --check app/static/js/app.js` and
      `node --check app/static/js/filters.js` → clean.
- [ ] `.\.venv\Scripts\python.exe -m alembic check` → no new operations.
- [ ] No temporary passwords, scratch files or test uploads remain in `data/`.
- [ ] Record the results and attach screenshots in `docs/screenshots/cycle-b/`.

---

## Rollback

- Code: revert the Cycle B changes (no commit is required for rollback testing).
- Schema: `.\.venv\Scripts\python.exe -m alembic downgrade f1a2b3c4d5e6`
  removes `submissions.edit_authorised_*` and `role_permissions`.
- Data: restore `data/backups/manual-cycle-b-<date>.db` if the sample dataset was
  changed during testing.
- Soft-deleted records can be restored from **Trash** without a database restore.
