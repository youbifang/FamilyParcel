# Features (English)

This page describes the full capabilities of FamilyParcel 4.7.3. Roles: **Admin** (global), **Leader** (per group), **Member** (personal).

## 1. Pickup board

- **Multi-platform aggregation**: waiting parcels from Taobao, Pinduoduo and JD merged into one list, deduplicated by `hub_key` so the same parcel never shows twice.
- **State machine**: in transit → out for delivery → arrived → picked / rejected / archived. A manual "picked" mark can be undone; once undone the platform won't flip it back and no further push is sent.
- **Freshness**: shows last update time; stale entries are flagged.
- **Storage-location detection**: recognizes Cainiao Station, Cainiao Guoguo, TD Express, supermarkets, convenience stores, pickup points, collection points, self-pickup points, lockers, guard desks, etc. from logistics text, shown on the board and in notifications; can be corrected manually.
- **Search & pagination**: by pickup code, status, item name, platform or storage location.
- **Manual entry**: register a pickup code even without a store account (platform required; item and location optional).
- **Private pickups**: a member can hide a parcel from the group board and group notifications; still visible to them and reversible anytime; admin keeps a management view with a private marker.

## 2. Store integration

- **Platforms**: Taobao / Pinduoduo / JD.
- **Three binding methods**:
  1. **QR login**: the collector opens the login page and screenshots a QR code shown in the frontend; scan with your phone. Codes expire in ~2 minutes and refresh automatically;
  2. **Cookie import**: paste cookies from a logged-in browser session, useful when QR login keeps failing;
  3. **Assisted verification**: on a slider / SMS / voice / security challenge, watch the collector's browser live in the frontend and click/type to complete it; a scrape runs immediately after success.
- **Self-service**: members bind/rebind/unbind their own accounts; leaders manage their group, admins manage all. Unbinding clears login state but keeps pickup history.
- **Scheduled collection**: every 15 minutes by default (`interval_min` in `config.json`); binding triggers an immediate scrape.
- **Raw page dumps**: scraped HTML / JSON is saved under `dump/` so parsers can be tuned after store page changes without rebuilding the frontend.

> Scrapers and parsers for Kuaishou / Douyin / Dewu are kept in the repo but disabled by default in 4.7.2 because their pages and anti-bot controls are not mature. The collector API rejects binding requests for those platforms.

## 3. Access control & security

- **Three roles**: Admin / Leader / Member. Leaders only manage their own group's members and bindings, with no access to global settings.
- **Controlled registration**: open registration can be disabled; members join via invite codes or are created by admin/leader.
- **Invite codes**:
  - Group invites: join a specific family group, under "My Groups";
  - Personal invites: invite an independent member, under "Profile → Personal Settings";
  - Two separate features, both refresh roughly every 15 minutes.
- **Login protection**: image CAPTCHA, optional slider, login-failure throttling; session in HttpOnly cookie `fp_sid`.
- **Permission errors**: 401/403 return actionable hints shown in both UIs; avatar upload and directory migration failures include the NAS path and fix steps.
- **QR safety**: tokenized links, path-traversal protection; the assisted view only shows your own account's browser.
- **Notification safety**: SSRF protection for Webhook / Bark; email header-injection protection.

## 4. Groups & privacy

- **Multiple groups**: join several family groups; switch the view scope at the top and the board, accounts and notes filter together.
- **Private space for ungrouped users**: new registrations belong to no group; their pickups go to `self:<uid>`, visible only to them. Admin can assign a group when creating a member. Private pickups never leak into a group after joining.
- **Leave & delete**: leaving a group keeps data; full account deletion removes the account and related records.
- **Leader transfer**: transfer leadership with automatic demotion; optionally stop sharing a group.

## 5. Notes

- Group notes to one member or everyone, shown as avatar bubbles;
- **Per-user read state**: unread highlighted, click to mark read, bulk mark-read;
- **Search, pagination, multi-select hide**: hiding only removes the note from a member's frontend list; the original record stays in the DB. The admin notes page searches by content/person/group and shows which members hid each note.
- New notes are pushed through each recipient's configured notification channels.

## 6. Notifications

- **Six channels**: Bark, Email (SMTP), Telegram bot, WeCom bot, DingTalk bot, custom Webhook;
- **Per-user config**: each person uses their own channels and targets; notifications follow the recipient's preferences; one failing channel doesn't affect others;
- **Per-channel tests**: send a test from personal settings or the admin panel;
- **Three triggers**: instant new-arrival alert, daily pending summary, pickup-timeout reminder — all include the storage location;
- **Quiet hours**: mute mobile push during a configurable window and summarize afterwards;
- **Admin SMTP settings** with test.

## 7. Personalization

- **Avatars**: random background color at registration; default avatar generated from the first character of the nickname; members can upload a custom avatar or reset; the avatar storage path can be changed in admin with automatic migration of existing files.
- **Personal settings**: username and password editing gated by admin switches; notification preferences; personal invite-code management.
- **Server port**: change the binding port in admin "Overview → Server Port" with validation, persistence and an automatic container restart.

## 8. Operations & extensibility

- **Multi-database**: SQLAlchemy for SQLite / PostgreSQL / MySQL / MariaDB / SQL Server / Oracle, with dialect-agnostic schema and migrations; a DB-info health check and a cross-database migration tool (`app.migrate_db`).
- **Permission self-check**: admin page plus startup logs, with concrete NAS paths on failure.
- **Health checks**: `/health` reports version and port; collector `/health` returns `{"ok": true}`.
- **Tests**: 70+ unit tests under `backend/tests/` covering DB compatibility, notifications, permissions, no-default-group, note notifications and assisted views.

---

The full changelog lives in the `CHANGELOG` constant in `backend/app/core.py`.
