# Calibre-Web Automated — Custom Build

Custom Docker image based on
[Calibre-Web Automated](https://github.com/crocodilestick/Calibre-Web-Automated)
v4.0.8 (base image digest pinned in the `Dockerfile`).

This build adds:

1. **Persistent custom logo / branding**
2. **Announcement bar (login page + pinned after login)**
3. **Simultaneous local-account and LDAP login**
4. **Local account → LDAP auto-provisioning**
5. **Startup reliability fixes for restricted networks**
6. **SQLite concurrency / deadlock fix (504 hang prevention)**

## Features

### 1. Logo / Branding

- New admin page: **Admin → Logo & Branding** (`/admin/branding`).
- Upload SVG / PNG / JPG / JPEG / WEBP / GIF / ICO (max 2 MB), with file magic
  validation.
- Per-location display toggles:
  - login page
  - navigation bar
  - site title next to the navigation bar logo
  - browser favicon
- One-click removal to restore the built-in default logo.
- SVG uploads reject active content (scripts, event handlers, foreignObject,
  etc.) and are served with a strict sandboxing Content-Security-Policy.
- Files are stored in the persistent config directory `/config/custom`:
  - `logo.<ext>` — active custom logo
  - `branding.json` — display options
- Served through a public route `/custom-logo?v=<mtime>` so the login page
  can show the logo before authentication.

### 2. Announcement Bar

- Configured in the same **Admin → Logo & Branding** page (`/admin/branding`).
- Can be shown:
  - inside the login card on the login page (`show_on_login`), and/or
  - pinned at the top of every page after login (`show_after_login`).
- Fields: enabled, title (120 chars), message (2000 chars), style
  (`info` / `warning` / `success` / `danger`), and whether users may close it.
- Text is auto-escaped (HTML is never interpreted) and line breaks in the
  message are preserved.
- Closing an announcement is remembered per browser in `localStorage`, keyed by
  location and announcement `version`; the admin can bump the version simply by
  changing the announcement so a previously closed banner reappears.
- Stored in the persistent config directory:
  - `/config/custom/announcement.json`
- Removing the announcement deletes that file and returns to the disabled state.

### 3. Local Accounts + LDAP

- Config login type remains `LDAP` (`config_login_type = 1`), with the UI label
  updated to *“Use LDAP Authentication (local accounts also available)”*.
- Login order:
  1. Local password (`user.password`) is checked first.
  2. If that does not succeed and LDAP is enabled, LDAP bind is attempted.
  3. Either method logs the user in.
- If LDAP is unreachable or the LDAP password is wrong, local accounts still
  log in normally.
- LDAP users are auto-created according to `config_ldap_auto_create_users`
  (existing upstream behaviour preserved).
- **Legacy local accounts with the same e-mail:** if a local account already
  uses the LDAP user's `mail` address under a different user name (for example
  an old account registered with the e-mail address as its user name), the
  LDAP login links to that account by renaming it to the LDAP `uid` instead of
  failing with *“Found an existing account for this Email address”*. Shelves
  and reading state are kept; the old local password keeps working with the
  new user name (dual login).
- OPDS / HTTP Basic Auth (`usermanagement.verify_password`) uses the same
  local-first + LDAP fallback logic.
- Password reset applies to local accounts; the login page shows the
  “Forgot Password?” button whenever a mail server is configured.

### 4. Local Account → LDAP Auto-Provisioning

- New admin-only page: **Admin → LDAP Sync** (`/admin/ldap-sync`, also
  reachable from a button on **Admin → Users**).
- Requires LDAP login mode (`config_login_type = 1`) and an LDAP service
  account with write permission (LLDAP: member of `lldap_admin`).
- **Automatic provisioning** (disabled by default):
  - After a successful local password login, if the account is missing in
    LDAP it is created automatically.
  - `Guest` and accounts without a local password are ignored.
  - Existing LDAP accounts (and their passwords/attributes) are never modified.
  - With **password sync** enabled (default), the local login password is set
    as the LDAP password immediately using LDAP `modify` / `userPassword`
    (LLDAP rejects passwords on `add`).
  - LDAP connection, permission, duplicate or attribute errors are caught,
    logged and shown on the admin page; they never block local login.
  - If the local account's e-mail is already used by an LDAP account with a
    different `uid` (e.g. a user created directly in LLDAP), no duplicate is
    attempted: the account is reported as existing and skipped.
- **Manual batch sync**:
  - Creates missing LDAP entries for every real local account that has a local
    password. Existing LDAP accounts are skipped.
  - Local password hashes cannot be converted to plaintext, so batch-created
    entries are created without a password and tracked in `pending_password`.
  - On the account's next successful local login, the initial LDAP password is
    filled in only when LLDAP still reports `pwdChangedTime == creationDate`
    (no password was ever set). If a password was set externally in LDAP, it
    is preserved and the account is removed from `pending_password`.
  - **Production warning:** batch sync creates one LDAP entry per local
    account with a password. Test it against an isolated configuration/database
    first.
- State is stored in `/config/custom/ldap_sync.json`:
  - `auto_provision`, `sync_password`, `pending_password`, `events`,
    `last_result`, `counters`, `last_success`.
  - Plaintext passwords are never written to the state file or logs.
- Admin routes are CSRF-protected and require both login and admin rights.

### 5. Startup Reliability

- The upstream `DOCKER_MODS=linuxserver/mods:universal-calibre` startup mod is
  no longer needed: the base image already bundles Calibre 9.1.0 in
  `/app/calibre`.
- The `Dockerfile` symlinks `/app/calibre/*` executables into `/usr/bin`
  (`ebook-convert`, `calibredb`, `calibre`, …), which is equivalent to what
  the LSIO mod provided. This avoids startup hangs when GitHub raw content is
  unreachable/black-holed.
- `/usr/local/bin/curl` wraps the system curl with
  `-4 --connect-timeout 5 --retry 3 --retry-delay 1 --max-time 120` as a
  fallback for any remaining startup network calls.

### 6. SQLite Concurrency / Deadlock Fix

- **Problem:** `CalibreDB` used a SQLAlchemy `StaticPool`, so every
  thread shared one `sqlite3` connection. The main request thread and the
  background `WorkerThread` (duplicate scan, etc.) could each hold the
  Python GIL while waiting on the other's SQLite connection mutex,
  freezing the whole process and causing 504 gateway timeouts.
- **Fix (`cps/db.py`):** replace `StaticPool` with `QueuePool` and set up
  every new connection via a SQLAlchemy `connect` event: `ATTACH` the
  calibre/app databases, apply WAL timing, and register the custom SQLite
  functions (`lower`, `uuid4`, `title_sort`) on each connection.
- `CalibreDB.session` is now a per-thread property backed by
  `scoped_session`, so background tasks using the global `calibre_db` get
  their own Session and pooled connection instead of the main thread's.
  `dispose()`/`reconnect` close tracked sessions from all threads.
- **Fix (`cps/ub.py`):** `ub.session` is exposed as the `scoped_session`
  proxy (thread-local Session per thread), preventing background tasks
  from sharing the main thread's `app.db` Session/connection.

## File Manifest (`cps/`)

- `db.py` *(new)* — patched `CalibreDB`: pooled per-connection SQLite,
  `ATTACH`/PRAGMA/function connect event, per-thread sessions (deadlock fix).
- `ub.py` — uses the `scoped_session` proxy for `ub.session` (thread-local
  app.db sessions) and removes the scoped session cleanly in `dispose()`.
- `custom_branding.py` *(new)* — logo and announcement storage, validation,
  upload/remove/settings/announcement routes and template context.
- `custom_ldap_sync.py` *(new)* — local → LDAP sync core, state persistence,
  login hook, admin page/settings/batch routes.
- `render_template.py` — injects `branding` and `site_announcement` context
  into templates.
- `main.py` — registers the `branding` and `ldap_sync` blueprints.
- `web.py` — local-first + LDAP fallback login, plus post-local-login LDAP
  provisioning hook (errors isolated from login).
- `usermanagement.py` — local-first + LDAP fallback for OPDS/Basic Auth,
  including the same provisioning hook.
- `templates/login.html` — custom logo and login-page announcement support;
  password reset button condition.
- `templates/layout.html` — favicon, navigation bar branding and pinned
  post-login announcement; loads `cwa-announcement.js`.
- `templates/admin.html` — adds **Logo & Branding** and **LDAP Sync** buttons.
- `templates/cwa_branding.html` *(new)* — the Logo & Branding admin page
  (logo + announcement bar settings).
- `templates/cwa_ldap_sync.html` *(new)* — the LDAP Sync admin page.
- `templates/config_edit.html` — clarifies that local accounts remain available
  in LDAP mode.
- `static/css/cwa.css` — custom logo and announcement styles.
- `static/js/cwa-announcement.js` *(new)* — dismissible announcement state.

## Build

```bash
docker build -t calibre-web-custom:v4.0.8-branding6 .
```

Or use the published image (Alibaba Cloud ACR):

```bash
docker pull registry.cn-hangzhou.aliyuncs.com/xfang/calibre-web-automated:v4.0.8-branding6
```

See [`docker-compose.example.yml`](docker-compose.example.yml) for a sample
service definition.

## Upgrading the Upstream Base Image

1. Back up `app.db`, `cwa.db` and the current `docker-compose.yml`.
2. Pull the new upstream image and record its digest.
3. Extract the modified files listed above from the new image; re-apply the
   patches/new files in this repository (upstream code may have changed).
4. Update the `FROM` digest in `Dockerfile`, build with a new tag (e.g.
   `calibre-web-custom:vX.Y.Z-branding6`) and update compose.
5. Verify: login page/navbar logo, `/admin/branding`, announcement bar
   (login page and pinned after login), local login, LDAP login,
   `/admin/ldap-sync` (settings, batch sync, error isolation).

## Rollback

Restore the previous `docker-compose.yml` (pointing to the original upstream
image) and run:

```bash
docker compose up -d
```

The custom logo, announcement and LDAP sync state files in `/config/custom`
do not affect the upstream image (LDAP sync state can be removed if desired).

## License

GPL-3.0-or-later. This repository contains modifications to Calibre-Web and
Calibre-Web Automated, which are distributed under GPL-3.0-or-later; see
[`LICENSE`](LICENSE). Upstream project:
<https://github.com/crocodilestick/Calibre-Web-Automated>.
