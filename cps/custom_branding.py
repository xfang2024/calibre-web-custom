# -*- coding: utf-8 -*-
# Custom branding (logo) support for the local Calibre-Web Automated build.
#
# Storage lives in /config/custom (persistent, bind-mounted /mnt/d/calibre/config/custom)
# so customisations survive container recreation and image upgrades.
#
# Files:
#   /config/custom/logo.<ext>      - the uploaded custom logo (svg/png/jpg/jpeg/webp/gif/ico)
#   /config/custom/branding.json   - display options (where the logo is shown)
#   /config/custom/announcement.json - announcement bar content and display options

import json
import os
import re
import time

from flask import Blueprint, abort, flash, redirect, request, send_file, url_for
from flask_babel import gettext as _

from . import csrf, logger
from .admin import admin_required
from .render_template import render_title_template
from .usermanagement import user_login_required

log = logger.create()

branding = Blueprint('branding', __name__)

ALLOWED_EXTENSIONS = ('svg', 'png', 'jpg', 'jpeg', 'webp', 'gif', 'ico')
MIME_TYPES = {
    'svg': 'image/svg+xml',
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
    'gif': 'image/gif',
    'ico': 'image/x-icon',
}
MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MB

DEFAULT_BRANDING = {
    'show_in_login': True,
    'show_in_navbar': True,
    'show_navbar_title': True,
    'show_in_favicon': True,
}

DEFAULT_ANNOUNCEMENT = {
    'enabled': False,
    'title': '',
    'message': '',
    'style': 'info',
    'show_on_login': True,
    'show_after_login': True,
    'dismissible': True,
    'version': 0,
}
ALLOWED_ANNOUNCEMENT_STYLES = ('info', 'warning', 'success', 'danger')
MAX_ANNOUNCEMENT_TITLE = 120
MAX_ANNOUNCEMENT_MESSAGE = 2000
ANNOUNCEMENT_CONTENT_KEYS = (
    'enabled', 'title', 'message', 'style',
    'show_on_login', 'show_after_login', 'dismissible',
)

_SAFE_SVG_RE = re.compile(r'<\s*svg[\s>]', re.IGNORECASE)
_DANGEROUS_SVG_PATTERNS = [
    re.compile(r'<\s*script\b', re.IGNORECASE),
    re.compile(r'<\s*foreignObject\b', re.IGNORECASE),
    re.compile(r'<!ENTITY\b', re.IGNORECASE),
    re.compile(r'(?i)\s+on[a-z]+\s*='),
    re.compile(r'javascript\s*:', re.IGNORECASE),
    re.compile(r'<\s*iframe\b', re.IGNORECASE),
    re.compile(r'<\s*embed\b', re.IGNORECASE),
    re.compile(r'<\s*object\b', re.IGNORECASE),
]


def _branding_dir():
    return os.environ.get('CWA_BRANDING_DIR', '/config/custom')


def _meta_path():
    return os.path.join(_branding_dir(), 'branding.json')


def _announcement_path():
    return os.path.join(_branding_dir(), 'announcement.json')


def _ensure_dir():
    path = _branding_dir()
    os.makedirs(path, exist_ok=True)
    return path


def _read_meta():
    meta = dict(DEFAULT_BRANDING)
    try:
        with open(_meta_path(), 'r', encoding='utf-8') as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            for key in DEFAULT_BRANDING:
                if key in stored:
                    meta[key] = bool(stored[key])
    except (OSError, ValueError, TypeError):
        pass
    return meta


def _write_meta(meta):
    _ensure_dir()
    data = {key: bool(meta.get(key, default)) for key, default in DEFAULT_BRANDING.items()}
    tmp_path = _meta_path() + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    os.replace(tmp_path, _meta_path())
    try:
        os.chmod(_meta_path(), 0o664)
    except OSError:
        pass
    return data


def _logo_candidates():
    base = _branding_dir()
    for ext in ALLOWED_EXTENSIONS:
        yield ext, os.path.join(base, 'logo.' + ext)


def _find_logo():
    """Return (path, ext, mtime) for the active custom logo, or (None, None, 0)."""
    for ext, path in _logo_candidates():
        if os.path.isfile(path):
            try:
                mtime = int(os.path.getmtime(path))
            except OSError:
                mtime = 0
            return path, ext, mtime
    return None, None, 0


def _remove_logo_files():
    removed = False
    for _ext, path in _logo_candidates():
        try:
            if os.path.isfile(path):
                os.remove(path)
                removed = True
        except OSError as exc:
            log.warning("Could not remove custom logo %s: %s", path, exc)
    return removed


def get_branding_context():
    """Template helper: current branding state for login/layout templates."""
    meta = _read_meta()
    path, ext, mtime = _find_logo()
    logo_url = None
    if path:
        try:
            logo_url = url_for('branding.custom_logo', v=str(mtime))
        except Exception:
            logo_url = '/custom-logo?v=%s' % mtime
    return {
        'has_custom_logo': bool(path),
        'logo_url': logo_url,
        'logo_ext': ext,
        'logo_mtime': mtime,
        'show_in_login': meta['show_in_login'],
        'show_in_navbar': meta['show_in_navbar'],
        'show_navbar_title': meta['show_navbar_title'],
        'show_in_favicon': meta['show_in_favicon'],
    }


def _normalize_announcement(raw):
    """Coerce stored/form announcement data into the canonical shape."""
    if not isinstance(raw, dict):
        raw = {}
    style = str(raw.get('style', 'info') or 'info').strip().lower()
    if style not in ALLOWED_ANNOUNCEMENT_STYLES:
        style = 'info'
    title = raw.get('title', '')
    message = raw.get('message', '')
    if not isinstance(title, str):
        title = ''
    if not isinstance(message, str):
        message = ''
    title = title.replace('\r\n', '\n').replace('\r', '\n').strip()[:MAX_ANNOUNCEMENT_TITLE]
    message = message.replace('\r\n', '\n').replace('\r', '\n').strip()[:MAX_ANNOUNCEMENT_MESSAGE]
    try:
        version = int(raw.get('version', 0) or 0)
    except (TypeError, ValueError):
        version = 0
    if version < 0:
        version = 0
    return {
        'enabled': bool(raw.get('enabled', False)),
        'title': title,
        'message': message,
        'style': style,
        'show_on_login': bool(raw.get('show_on_login', True)),
        'show_after_login': bool(raw.get('show_after_login', True)),
        'dismissible': bool(raw.get('dismissible', True)),
        'version': version,
    }


def _read_announcement():
    data = dict(DEFAULT_ANNOUNCEMENT)
    try:
        with open(_announcement_path(), 'r', encoding='utf-8') as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            data = _normalize_announcement(stored)
    except (OSError, ValueError, TypeError):
        pass
    return data


def _write_announcement(data):
    _ensure_dir()
    payload = _normalize_announcement(data)
    tmp_path = _announcement_path() + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False, sort_keys=True)
    os.replace(tmp_path, _announcement_path())
    try:
        os.chmod(_announcement_path(), 0o664)
    except OSError:
        pass
    return payload


def get_announcement_context():
    """Template helper: current announcement state for login/layout/admin templates."""
    data = _read_announcement()
    data['has_file'] = os.path.isfile(_announcement_path())
    data['has_text'] = bool(data['title'] or data['message'])
    data['visible'] = bool(data['enabled'] and data['has_text'])
    return data


def _validate_logo(ext, data):
    """Validate uploaded logo bytes. Returns error message or None."""
    if not data:
        return _("The uploaded file is empty.")
    if len(data) > MAX_LOGO_BYTES:
        return _("The logo is too large. Maximum size is 2 MB.")
    if ext == 'svg':
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError:
            return _("The SVG file is not valid UTF-8 text.")
        if not _SAFE_SVG_RE.search(text):
            return _("The file does not look like a valid SVG image.")
        for pattern in _DANGEROUS_SVG_PATTERNS:
            if pattern.search(text):
                return _("The SVG contains disallowed active content (scripts/event handlers).")
        return None
    if ext == 'png':
        if not data.startswith(b'\x89PNG\r\n\x1a\n'):
            return _("The file is not a valid PNG image.")
    elif ext in ('jpg', 'jpeg'):
        if not data.startswith(b'\xff\xd8\xff'):
            return _("The file is not a valid JPEG image.")
    elif ext == 'gif':
        if not (data.startswith(b'GIF87a') or data.startswith(b'GIF89a')):
            return _("The file is not a valid GIF image.")
    elif ext == 'webp':
        if not (len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP'):
            return _("The file is not a valid WebP image.")
    elif ext == 'ico':
        if not data.startswith(b'\x00\x00\x01\x00'):
            return _("The file is not a valid ICO image.")
    return None


def _save_logo(storage):
    """Validate and persist an uploaded logo. Returns (ok, message)."""
    filename = (storage.filename or '').strip()
    if not filename:
        return False, _("Please choose a logo file to upload.")
    ext = os.path.splitext(filename)[1].lower().lstrip('.')
    if ext not in ALLOWED_EXTENSIONS:
        return False, _("Unsupported file type. Allowed: SVG, PNG, JPG, JPEG, WEBP, GIF, ICO.")
    data = storage.read(MAX_LOGO_BYTES + 1)
    error = _validate_logo(ext, data)
    if error:
        return False, error

    directory = _ensure_dir()
    target = os.path.join(directory, 'logo.' + ext)
    tmp_path = target + '.tmp'
    try:
        with open(tmp_path, 'wb') as fh:
            fh.write(data)
        os.chmod(tmp_path, 0o644)
        # Remove any other logo extensions first so only one logo is active
        for old_ext, old_path in _logo_candidates():
            if old_path != target and os.path.isfile(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass
        os.replace(tmp_path, target)
    except OSError as exc:
        log.error("Failed to save custom logo: %s", exc)
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return False, _("Could not save the logo. Please check permissions on the config directory.")
    log.info("Custom logo updated: %s (%d bytes)", target, len(data))
    return True, _("Logo updated successfully.")


@branding.route('/custom-logo')
def custom_logo():
    path, ext, _mtime = _find_logo()
    if not path:
        abort(404)
    response = send_file(path, mimetype=MIME_TYPES.get(ext, 'application/octet-stream'),
                         conditional=True, max_age=3600)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    if ext == 'svg':
        response.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return response


@branding.route('/admin/branding', methods=['GET'])
@user_login_required
@admin_required
def branding_page():
    ctx = get_branding_context()
    return render_title_template(
        'cwa_branding.html',
        title=_("Logo & Branding"),
        page="cwa-branding",
        branding_ctx=ctx,
        announcement_ctx=get_announcement_context(),
        allowed_extensions=ALLOWED_EXTENSIONS,
        max_logo_mb=MAX_LOGO_BYTES // (1024 * 1024),
        max_announcement_title=MAX_ANNOUNCEMENT_TITLE,
        max_announcement_message=MAX_ANNOUNCEMENT_MESSAGE,
        branding_dir=_branding_dir(),
    )


@csrf.exempt
@branding.route('/admin/branding/upload', methods=['POST'])
@user_login_required
@admin_required
def upload_logo():
    storage = request.files.get('logo')
    if storage is None:
        flash(_("Please choose a logo file to upload."), category="error")
        return redirect(url_for('branding.branding_page'))
    ok, message = _save_logo(storage)
    flash(message, category="success" if ok else "error")
    return redirect(url_for('branding.branding_page'))


@csrf.exempt
@branding.route('/admin/branding/settings', methods=['POST'])
@user_login_required
@admin_required
def save_branding_settings():
    meta = {key: (key in request.form) for key in DEFAULT_BRANDING}
    _write_meta(meta)
    flash(_("Logo display settings saved."), category="success")
    return redirect(url_for('branding.branding_page'))


@csrf.exempt
@branding.route('/admin/branding/remove', methods=['POST'])
@user_login_required
@admin_required
def remove_logo():
    if _remove_logo_files():
        flash(_("Custom logo removed. The default logo is shown again."), category="info")
    else:
        flash(_("No custom logo is currently set."), category="info")
    return redirect(url_for('branding.branding_page'))


@csrf.exempt
@branding.route('/admin/branding/announcement', methods=['POST'])
@user_login_required
@admin_required
def save_announcement():
    existing = _read_announcement()
    title = (request.form.get('title') or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    message = (request.form.get('message') or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    enabled = 'enabled' in request.form
    style = (request.form.get('style') or 'info').strip().lower()
    if style not in ALLOWED_ANNOUNCEMENT_STYLES:
        style = 'info'
    if len(title) > MAX_ANNOUNCEMENT_TITLE:
        flash(_("The announcement title is too long (maximum %(n)d characters).") % {'n': MAX_ANNOUNCEMENT_TITLE}, category="error")
        return redirect(url_for('branding.branding_page'))
    if len(message) > MAX_ANNOUNCEMENT_MESSAGE:
        flash(_("The announcement message is too long (maximum %(n)d characters).") % {'n': MAX_ANNOUNCEMENT_MESSAGE}, category="error")
        return redirect(url_for('branding.branding_page'))
    if enabled and not title and not message:
        flash(_("Please enter a title or a message before enabling the announcement."), category="error")
        return redirect(url_for('branding.branding_page'))
    new_data = {
        'enabled': enabled,
        'title': title,
        'message': message,
        'style': style,
        'show_on_login': 'show_on_login' in request.form,
        'show_after_login': 'show_after_login' in request.form,
        'dismissible': 'dismissible' in request.form,
        'version': int(existing.get('version', 0) or 0),
    }
    if any(new_data[key] != existing.get(key) for key in ANNOUNCEMENT_CONTENT_KEYS):
        new_data['version'] = int(existing.get('version', 0) or 0) + 1
    try:
        saved = _write_announcement(new_data)
    except OSError as exc:
        log.error("Failed to save announcement: %s", exc)
        flash(_("Could not save the announcement. Please check permissions on the config directory."), category="error")
        return redirect(url_for('branding.branding_page'))
    log.info("Announcement updated: enabled=%s version=%s", saved['enabled'], saved['version'])
    flash(_("Announcement saved."), category="success")
    return redirect(url_for('branding.branding_page'))


@csrf.exempt
@branding.route('/admin/branding/announcement/remove', methods=['POST'])
@user_login_required
@admin_required
def remove_announcement():
    removed = False
    for path in (_announcement_path(), _announcement_path() + '.tmp'):
        try:
            if os.path.isfile(path):
                os.remove(path)
                removed = True
        except OSError as exc:
            log.warning("Could not remove announcement file %s: %s", path, exc)
    if removed:
        log.info("Announcement removed")
        flash(_("Announcement removed."), category="info")
    else:
        flash(_("No announcement is currently configured."), category="info")
    return redirect(url_for('branding.branding_page'))
