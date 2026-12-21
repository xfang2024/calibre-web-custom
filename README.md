# Calibre-Web Automated — Custom Build

Custom Docker image based on
[Calibre-Web Automated](https://github.com/crocodilestick/Calibre-Web-Automated)
v4.0.8 (base image digest pinned in the `Dockerfile`).

This build adds:

1. **Persistent custom logo / branding**
2. **Announcement bar (login page + pinned after login)**
3. **Simultaneous local-account and LDAP login**
4. **Startup reliability fixes for restricted networks**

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
- OPDS / HTTP Basic Auth (`usermanagement.verify_password`) uses the same
  local-first + LDAP fallback logic.
- Password reset applies to local accounts; the login page shows the
  “Forgot Password?” button whenever a mail server is configured.

### 4. Startup Reliability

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

## File Manifest (`cps/`)

- `custom_branding.py` *(new)* — logo and announcement storage, validation,
  upload/remove/settings/announcement routes and template context.
- `render_template.py` — injects `branding` and `site_announcement` context
  into templates.
- `main.py` — registers the `branding` blueprint.
- `web.py` — rewrites `login_post()` to local-first + LDAP fallback; preserves
  strict CSP for SVG logo responses.
- `usermanagement.py` — rewrites `verify_password()` to local-first + LDAP
  fallback (including auto-creation).
- `templates/login.html` — custom logo and login-page announcement support;
  password reset button condition.
- `templates/layout.html` — favicon, navigation bar branding and pinned
  post-login announcement; loads `cwa-announcement.js`.
- `templates/admin.html` — adds the **Logo & Branding** button.
- `templates/cwa_branding.html` *(new)* — the Logo & Branding admin page
  (logo + announcement bar settings).
- `templates/config_edit.html` — clarifies that local accounts remain available
  in LDAP mode.
- `static/css/cwa.css` — custom logo and announcement styles.
- `static/js/cwa-announcement.js` *(new)* — dismissible announcement state.

## Build

```bash
docker build -t calibre-web-custom:v4.0.8-branding2 .
```

Or use the published image (Alibaba Cloud ACR):

```bash
docker pull registry.cn-hangzhou.aliyuncs.com/xfang/calibre-web-automated:v4.0.8-branding2
```

See [`docker-compose.example.yml`](docker-compose.example.yml) for a sample
service definition.

## Upgrading the Upstream Base Image

1. Back up `app.db`, `cwa.db` and the current `docker-compose.yml`.
2. Pull the new upstream image and record its digest.
3. Extract the modified files listed above from the new image; re-apply the
   patches/new files in this repository (upstream code may have changed).
4. Update the `FROM` digest in `Dockerfile`, build with a new tag (e.g.
   `calibre-web-custom:vX.Y.Z-branding2`) and update compose.
5. Verify: login page/navbar logo, `/admin/branding`, announcement bar
   (login page and pinned after login), local login, LDAP login.

## Rollback

Restore the previous `docker-compose.yml` (pointing to the original upstream
image) and run:

```bash
docker compose up -d
```

The custom logo and announcement files in `/config/custom` do not affect the
upstream image.

## License

GPL-3.0-or-later. This repository contains modifications to Calibre-Web and
Calibre-Web Automated, which are distributed under GPL-3.0-or-later; see
[`LICENSE`](LICENSE). Upstream project:
<https://github.com/crocodilestick/Calibre-Web-Automated>.
