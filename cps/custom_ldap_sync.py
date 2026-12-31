# -*- coding: utf-8 -*-
# Local account -> LDAP automatic provisioning for the custom CWA build.
#
# Settings and recent run state are stored persistently in
# /config/custom/ldap_sync.json so they survive container recreation.
#
# Design rules:
#   * Disabled by default (auto_provision = False).
#   * Only missing LDAP entries are created; existing LDAP accounts and their
#     passwords/attributes are never overwritten by this module.
#   * Local authentication success is never affected by LDAP errors: every
#     LDAP operation is caught, logged and reported on the admin page.
#   * User passwords are never written to logs or the state file.

import json
import os
import re
import threading
import time
from datetime import datetime

from flask import Blueprint, flash, redirect, request, url_for
from flask_babel import gettext as _

from . import config, constants, logger, ub
from .admin import admin_required
from .render_template import render_title_template
from .usermanagement import user_login_required

log = logger.create()

ldap_sync = Blueprint('ldap_sync', __name__)

STATE_FILENAME = 'ldap_sync.json'
MAX_EVENTS = 80
LDAP_TIMEOUT = 5
MAX_NAME_LENGTH = 128
_EMAIL_RE = re.compile(r'^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$')

DEFAULT_STATE = {
    'auto_provision': False,
    'sync_password': True,
    'pending_password': [],
    'events': [],
    'last_result': None,
    'counters': {
        'created': 0,
        'password_set': 0,
        'failed': 0,
        'existing_skipped': 0,
    },
    'last_success': None,
}

_state_lock = threading.RLock()


class LdapSyncError(Exception):
    """Configuration or connection problem for LDAP provisioning."""


def _custom_dir():
    return os.environ.get('CWA_BRANDING_DIR', '/config/custom')


def _state_path():
    return os.path.join(_custom_dir(), STATE_FILENAME)


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _normalize_state(raw):
    if not isinstance(raw, dict):
        raw = {}
    pending = raw.get('pending_password', [])
    if not isinstance(pending, list):
        pending = []
    clean_pending = set()
    for item in pending:
        if isinstance(item, str) and item.strip():
            clean_pending.add(item.strip())
    pending_list = sorted(clean_pending, key=lambda name: name.lower())

    events = raw.get('events', [])
    if not isinstance(events, list):
        events = []
    clean_events = []
    for event in events:
        if not isinstance(event, dict):
            continue
        clean_events.append({
            'time': str(event.get('time', '') or ''),
            'level': str(event.get('level', 'info') or 'info'),
            'message': str(event.get('message', '') or ''),
        })
    clean_events = clean_events[-MAX_EVENTS:]

    counters = dict(DEFAULT_STATE['counters'])
    raw_counters = raw.get('counters', {})
    if isinstance(raw_counters, dict):
        for key in counters:
            try:
                counters[key] = max(0, int(raw_counters.get(key, 0) or 0))
            except (TypeError, ValueError):
                counters[key] = 0

    last_result = raw.get('last_result')
    if not isinstance(last_result, dict):
        last_result = None

    last_success = raw.get('last_success')
    if not isinstance(last_success, str) or not last_success:
        last_success = None

    return {
        'auto_provision': bool(raw.get('auto_provision', False)),
        'sync_password': bool(raw.get('sync_password', True)),
        'pending_password': pending_list,
        'events': clean_events,
        'last_result': last_result,
        'counters': counters,
        'last_success': last_success,
    }


def _read_state():
    data = _normalize_state({})
    try:
        with open(_state_path(), 'r', encoding='utf-8') as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            data = _normalize_state(stored)
    except (OSError, ValueError, TypeError):
        pass
    return data


def _write_state(state):
    payload = _normalize_state(state)
    directory = _custom_dir()
    try:
        os.makedirs(directory, exist_ok=True)
        tmp_path = _state_path() + '.tmp'
        with open(tmp_path, 'w', encoding='utf-8') as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False, sort_keys=True)
        os.replace(tmp_path, _state_path())
        try:
            os.chmod(_state_path(), 0o664)
        except OSError:
            pass
    except OSError as exc:
        log.error("Could not write LDAP sync state %s: %s", _state_path(), exc)
    return payload


def _add_event(state, level, message):
    text = str(message)
    state['events'].append({
        'time': _now_iso(),
        'level': level,
        'message': text,
    })
    if len(state['events']) > MAX_EVENTS:
        del state['events'][:-MAX_EVENTS]
    if level == 'error':
        log.error("LDAP sync: %s", text)
    elif level == 'warning':
        log.warning("LDAP sync: %s", text)
    else:
        log.info("LDAP sync: %s", text)


def _add_pending(state, username):
    if username not in state['pending_password']:
        state['pending_password'].append(username)
        state['pending_password'].sort(key=lambda name: name.lower())


def _remove_pending(state, username):
    state['pending_password'] = [name for name in state['pending_password'] if name != username]


def _ldap_login_enabled():
    return getattr(config, 'config_login_type', None) == constants.LOGIN_LDAP


def _ldap_settings():
    host = (getattr(config, 'config_ldap_provider_url', '') or '').strip()
    base_dn = (getattr(config, 'config_ldap_dn', '') or '').strip()
    bind_dn = (getattr(config, 'config_ldap_serv_username', '') or '').strip()
    bind_pw = getattr(config, 'config_ldap_serv_password_e', '') or ''
    user_filter = (getattr(config, 'config_ldap_user_object', '') or 'uid=%s').strip()
    try:
        port = int(getattr(config, 'config_ldap_port', 389) or 389)
    except (TypeError, ValueError):
        port = 389
    try:
        encryption = int(getattr(config, 'config_ldap_encryption', 0) or 0)
    except (TypeError, ValueError):
        encryption = 0

    if not _ldap_login_enabled():
        raise LdapSyncError(_("LDAP login is not enabled in the Calibre-Web configuration."))
    if not host:
        raise LdapSyncError(_("LDAP server host is not configured."))
    if not base_dn:
        raise LdapSyncError(_("LDAP base DN is not configured."))
    if not user_filter or user_filter.count('%s') != 1:
        raise LdapSyncError(_("LDAP user object filter must contain exactly one %s placeholder."))
    if port < 1 or port > 65535:
        raise LdapSyncError(_("LDAP server port is invalid."))
    if not bind_dn or not bind_pw:
        raise LdapSyncError(_("LDAP service account DN or password is not configured."))

    return {
        'host': host,
        'port': port,
        'base_dn': base_dn,
        'bind_dn': bind_dn,
        'bind_pw': bind_pw,
        'user_filter': user_filter,
        'encryption': encryption,
    }


def _config_summary():
    try:
        settings = _ldap_settings()
        scheme = 'ldaps' if settings['encryption'] == 2 else 'ldap'
        encryption_label = {0: _("None"), 1: _("STARTTLS"), 2: _("LDAPS")}.get(
            settings['encryption'], str(settings['encryption']))
        return {
            'available': True,
            'url': '%s://%s:%s' % (scheme, settings['host'], settings['port']),
            'host': settings['host'],
            'port': settings['port'],
            'base_dn': settings['base_dn'],
            'bind_dn': settings['bind_dn'],
            'user_filter': settings['user_filter'],
            'encryption': encryption_label,
            'password_configured': True,
            'error': None,
        }
    except LdapSyncError as exc:
        return {
            'available': False,
            'url': '',
            'host': (getattr(config, 'config_ldap_provider_url', '') or '').strip(),
            'port': getattr(config, 'config_ldap_port', ''),
            'base_dn': (getattr(config, 'config_ldap_dn', '') or '').strip(),
            'bind_dn': (getattr(config, 'config_ldap_serv_username', '') or '').strip(),
            'user_filter': (getattr(config, 'config_ldap_user_object', '') or '').strip(),
            'encryption': '',
            'password_configured': bool(getattr(config, 'config_ldap_serv_password_e', '')),
            'error': str(exc),
        }
    except Exception as exc:
        return {
            'available': False, 'url': '', 'host': '', 'port': '',
            'base_dn': '', 'bind_dn': '', 'user_filter': '', 'encryption': '',
            'password_configured': False, 'error': str(exc),
        }


def _eligible_local_user(user):
    """Only real local accounts with a local password are synchronised."""
    if user is None:
        return False
    try:
        name = (user.name or '').strip()
    except Exception:
        return False
    if not name or len(name) > MAX_NAME_LENGTH:
        return False
    if name.lower() == 'guest':
        return False
    try:
        if hasattr(user, 'role_anonymous') and user.role_anonymous():
            return False
    except Exception:
        pass
    password_hash = getattr(user, 'password', '') or ''
    if not str(password_hash).strip():
        return False
    return True


def _local_user_email(user):
    email = ''
    try:
        email = (user.email or '').strip()
    except Exception:
        email = ''
    if email and len(email) <= 254 and _EMAIL_RE.match(email):
        return email
    name = (getattr(user, 'name', '') or 'user').strip()
    safe = re.sub(r'[^A-Za-z0-9._+-]', '_', name) or 'user'
    return '%s@example.invalid' % safe


def _ldap_error_text(exc):
    try:
        if getattr(exc, 'args', None):
            info = exc.args[0]
            if isinstance(info, dict):
                desc = info.get('desc') or ''
                msg = info.get('info') or ''
                code = info.get('result')
                if msg and desc:
                    return '%s: %s' % (desc, msg)
                if msg or desc:
                    return str(msg or desc)
                if code is not None:
                    return 'LDAP error code %s' % code
            if len(exc.args) > 1 and exc.args[-1]:
                return str(exc.args[-1])
    except Exception:
        pass
    return str(exc)


def _import_ldap():
    try:
        import ldap
        import ldap.dn
        import ldap.filter
        return ldap
    except Exception as exc:
        raise LdapSyncError(_("python-ldap is not available: %s") % exc)


def _connect_ldap(settings):
    ldap = _import_ldap()
    scheme = 'ldaps' if settings['encryption'] == 2 else 'ldap'
    try:
        conn = ldap.initialize('%s://%s:%s' % (scheme, settings['host'], settings['port']))
        conn.set_option(ldap.OPT_REFERRALS, 0)
        conn.set_option(ldap.OPT_NETWORK_TIMEOUT, LDAP_TIMEOUT)
        conn.protocol_version = ldap.VERSION3
        if settings['encryption'] in (1, 2):
            try:
                ldap.set_option(ldap.OPT_X_TLS_REQUIRE_CERT, ldap.OPT_X_TLS_NEVER)
            except Exception:
                pass
        if settings['encryption'] == 1:
            conn.start_tls_s()
        conn.simple_bind_s(settings['bind_dn'], settings['bind_pw'])
        return conn
    except LdapSyncError:
        raise
    except Exception as exc:
        raise LdapSyncError(_("Could not connect/bind to LDAP server: %s") % _ldap_error_text(exc))


def _search_user(conn, settings, username):
    ldap = _import_ldap()
    escaped = ldap.filter.escape_filter_chars(username)
    try:
        query = settings['user_filter'] % escaped
    except (TypeError, ValueError) as exc:
        raise LdapSyncError(_("Invalid LDAP user filter: %s") % exc)
    results = conn.search_s(
        settings['base_dn'],
        ldap.SCOPE_SUBTREE,
        query,
        ['uid', 'cn', 'mail', 'sn', 'pwdchangedtime', 'creationdate'],
    )
    return [(dn, attrs) for dn, attrs in (results or []) if dn and isinstance(attrs, dict)]


def _first_attr(attrs, name):
    if not isinstance(attrs, dict):
        return None
    for key, values in attrs.items():
        if key.lower() == name.lower() and values:
            value = values[0]
            if isinstance(value, bytes):
                return value.decode('utf-8', 'replace')
            return str(value)
    return None


def _password_looks_unset(attrs):
    """Best-effort check that a pending account still has no password.

    LLDAP initialises pwdChangedTime to the account creation time and updates
    it when a password is set/changed, so equality means no password change
    has happened since the account was created (by our batch sync).  Servers
    that do not expose pwdChangedTime are treated as having no password yet,
    but only accounts we explicitly created without a password are pending.
    """
    pwd_changed = _first_attr(attrs, 'pwdchangedtime')
    created = _first_attr(attrs, 'creationdate')
    if not pwd_changed:
        return True
    if created and pwd_changed == created:
        return True
    return False


def _search_user_by_email(conn, settings, email):
    """Find an LDAP entry that already owns the given e-mail address."""
    ldap = _import_ldap()
    if not email or '@' not in email:
        return []
    escaped = ldap.filter.escape_filter_chars(email)
    results = conn.search_s(
        settings['base_dn'],
        ldap.SCOPE_SUBTREE,
        '(mail=%s)' % escaped,
        ['uid', 'cn', 'mail', 'sn', 'pwdchangedtime', 'creationdate'],
    )
    return [(dn, attrs) for dn, attrs in (results or []) if dn and isinstance(attrs, dict)]


def _create_ldap_user(conn, settings, username, email, display_name):
    ldap = _import_ldap()
    rdn = 'uid=%s' % ldap.dn.escape_dn_chars(username)
    dn = '%s,%s' % (rdn, settings['base_dn'])
    display = (display_name or username).strip()[:128] or username
    attrs = {
        'objectClass': [b'inetOrgPerson'],
        'uid': [username.encode('utf-8')],
        'cn': [display.encode('utf-8')],
        'sn': [display.encode('utf-8')],
        'mail': [email.encode('utf-8')],
    }
    conn.add_s(dn, list(attrs.items()))
    return dn


def _set_password(conn, dn, password):
    ldap = _import_ldap()
    conn.modify_s(dn, [(ldap.MOD_REPLACE, 'userPassword', [password.encode('utf-8')])])


def _sync_one(conn, settings, state, username, email, display_name, password, trigger):
    """Create (or, for pending password only, fill) one LDAP account.

    Returns a dict with 'status' in: exists, created, created_with_password,
    created_no_password, password_set, error.
    """
    username = (username or '').strip()
    outcome = {'username': username, 'status': 'error', 'detail': ''}
    if not username or len(username) > MAX_NAME_LENGTH:
        outcome['detail'] = _("Invalid username")
        _add_event(state, 'warning', "Skipped LDAP sync for invalid username")
        return outcome

    try:
        entries = _search_user(conn, settings, username)
    except Exception as exc:
        text = _ldap_error_text(exc)
        outcome['detail'] = text
        _add_event(state, 'error', "LDAP lookup failed for '%s': %s" % (username, text))
        return outcome

    pending = username in state['pending_password']
    if entries:
        existing_dn, existing_attrs = entries[0]
        if trigger == 'login' and pending and state['sync_password'] and password:
            if _password_looks_unset(existing_attrs):
                try:
                    _set_password(conn, existing_dn, password)
                except Exception as exc:
                    text = _ldap_error_text(exc)
                    outcome['detail'] = text
                    _add_event(state, 'warning',
                               "Existing LDAP account '%s' left unchanged; could not set initial password: %s" %
                               (username, text))
                    return outcome
                _remove_pending(state, username)
                state['counters']['password_set'] += 1
                outcome['status'] = 'password_set'
                outcome['detail'] = _("Initial password set for previously created account")
                _add_event(state, 'info',
                           "Set initial LDAP password for pending account '%s'" % username)
                return outcome
            # Password was set outside our sync (or cannot be proven empty):
            # never overwrite it, just stop tracking the pending account.
            _remove_pending(state, username)
            _add_event(state, 'info',
                       "Existing LDAP account '%s' already has a password; left unchanged" % username)
            outcome['status'] = 'exists'
            outcome['detail'] = _("Already exists in LDAP; left unchanged")
            return outcome
        if trigger == 'manual':
            state['counters']['existing_skipped'] += 1
        outcome['status'] = 'exists'
        outcome['detail'] = _("Already exists in LDAP; left unchanged")
        return outcome

    # The uid is missing, but the e-mail may already belong to an LDAP account
    # created under a different uid (for example a user who was added directly
    # in LLDAP while an old calibre-web local account still logs in with the
    # e-mail address as its user name). Never attempt a duplicate e-mail
    # creation: LLDAP would reject it with a UNIQUE constraint error.
    if email:
        try:
            same_mail = _search_user_by_email(conn, settings, email)
        except Exception:
            same_mail = []
        if same_mail:
            owner_dn, owner_attrs = same_mail[0]
            owner = _first_attr(owner_attrs, 'uid') or owner_dn
            if trigger == 'manual':
                state['counters']['existing_skipped'] += 1
            outcome['status'] = 'exists'
            outcome['detail'] = _("E-mail already used by LDAP account '%s'; left unchanged") % owner
            _add_event(state, 'info',
                       "LDAP account '%s' matches existing LDAP account '%s' by e-mail; skipped" %
                       (username, owner))
            return outcome

    # Missing entry: create it. Passwords are never included in the add request
    # (LLDAP rejects/ignores userPassword on ADD); set it with a modify REPLACE.
    try:
        display = (display_name or username).strip()
        dn = _create_ldap_user(conn, settings, username, email, display)
    except Exception as exc:
        text = _ldap_error_text(exc)
        outcome['detail'] = text
        state['counters']['failed'] += 1
        _add_event(state, 'error', "Could not create LDAP account '%s': %s" % (username, text))
        return outcome

    state['counters']['created'] += 1
    _add_event(state, 'info', "Created LDAP account '%s' (%s)" % (
        username, _("local login") if trigger == 'login' else _("manual sync")))

    if state['sync_password'] and password:
        try:
            _set_password(conn, dn, password)
        except Exception as exc:
            text = _ldap_error_text(exc)
            _add_pending(state, username)
            outcome['status'] = 'created_no_password'
            outcome['password_error'] = True
            outcome['detail'] = _("Created, but initial password could not be set: %s") % text
            _add_event(state, 'warning',
                       "Created LDAP account '%s' but could not set initial password: %s" %
                       (username, text))
            return outcome
        _remove_pending(state, username)
        state['counters']['password_set'] += 1
        outcome['status'] = 'created_with_password'
        outcome['detail'] = _("Created with initial password")
        _add_event(state, 'info', "Set initial LDAP password for new account '%s'" % username)
        return outcome

    _add_pending(state, username)
    outcome['status'] = 'created_no_password'
    outcome['password_error'] = False
    outcome['detail'] = _("Created without password")
    return outcome


def _status_lists():
    return {
        'created': [], 'existing': [], 'failed': [], 'skipped': [],
    }


def _append_status(result, outcome):
    status = outcome.get('status')
    username = outcome.get('username') or ''
    if status in ('created', 'created_with_password', 'created_no_password'):
        result['created'].append(username)
        if status == 'created_with_password':
            result.setdefault('password_set', []).append(username)
    elif status == 'password_set':
        result.setdefault('password_set', []).append(username)
    elif status == 'exists':
        result['existing'].append(username)
    else:
        result['failed'].append('%s (%s)' % (username, outcome.get('detail') or _("failed")))


def run_batch_sync():
    """Create missing LDAP entries for all local accounts with a password."""
    with _state_lock:
        state = _read_state()
        result = {
            'time': _now_iso(),
            'trigger': 'manual',
            'ok': False,
            'message': '',
            'total': 0,
            'created': [],
            'existing': [],
            'skipped': [],
            'failed': [],
        }
        conn = None
        try:
            settings = _ldap_settings()
            conn = _connect_ldap(settings)
            users = ub.session.query(ub.User).order_by(ub.User.id).all()
            eligible = []
            for user in users:
                if _eligible_local_user(user):
                    eligible.append(user)
                else:
                    name = (getattr(user, 'name', '') or '').strip()
                    if name:
                        result['skipped'].append(name)
            result['total'] = len(eligible)
            for user in eligible:
                try:
                    outcome = _sync_one(
                        conn, settings, state,
                        user.name, _local_user_email(user), user.name,
                        None, 'manual',
                    )
                except Exception as exc:
                    outcome = {'username': getattr(user, 'name', ''), 'status': 'error',
                               'detail': _ldap_error_text(exc)}
                    _add_event(state, 'error',
                               "Unexpected LDAP sync error for '%s': %s" %
                               (outcome['username'], outcome['detail']))
                _append_status(result, outcome)
            result['ok'] = not result['failed']
            if result['ok']:
                if result['created']:
                    result['message'] = _("LDAP sync completed: created %(created)d, already existed %(existing)d, skipped %(skipped)d.") % {
                        'created': len(result['created']),
                        'existing': len(result['existing']),
                        'skipped': len(result['skipped']),
                    }
                else:
                    result['message'] = _("No missing LDAP accounts to create (checked %(total)d local accounts).") % {
                        'total': result['total'],
                    }
                state['last_success'] = result['time']
            else:
                result['message'] = _("LDAP sync finished with %(failed)d problem(s); created %(created)d, already existed %(existing)d.") % {
                    'failed': len(result['failed']),
                    'created': len(result['created']),
                    'existing': len(result['existing']),
                }
        except Exception as exc:
            result['message'] = str(exc)
            _add_event(state, 'error', "Manual LDAP sync failed: %s" % exc)
        finally:
            if conn is not None:
                try:
                    conn.unbind_s()
                except Exception:
                    pass

        state['last_result'] = result
        _write_state(state)
        return result


def provision_after_local_login(user, password):
    """Hook run after a successful local password login (web + OPDS).

    Never raises; LDAP failures are logged and recorded in the state file.
    """
    if not user or not password or not _eligible_local_user(user):
        return None
    try:
        with _state_lock:
            state = _read_state()
            if not state['auto_provision']:
                return None
            if not _ldap_login_enabled():
                return None
            settings = _ldap_settings()
            conn = None
            try:
                conn = _connect_ldap(settings)
                outcome = _sync_one(
                    conn, settings, state,
                    user.name, _local_user_email(user), user.name,
                    password, 'login',
                )
            except Exception as exc:
                text = str(exc)
                outcome = {'username': user.name, 'status': 'error', 'detail': text}
                _add_event(state, 'error',
                           "LDAP auto-provisioning unavailable for '%s' after local login: %s" %
                           (user.name, text))
            finally:
                if conn is not None:
                    try:
                        conn.unbind_s()
                    except Exception:
                        pass

            if outcome.get('status') in ('created', 'created_with_password',
                                         'created_no_password', 'password_set'):
                password_problem = bool(outcome.get('password_error'))
                state['last_result'] = {
                    'time': _now_iso(),
                    'trigger': 'login',
                    'ok': not password_problem,
                    'message': "%s: %s" % (outcome.get('username'), outcome.get('detail') or outcome.get('status')),
                    'total': 1,
                    'created': [outcome.get('username')] if outcome.get('status', '').startswith('created') else [],
                    'existing': [],
                    'skipped': [],
                    'failed': [outcome.get('username')] if password_problem else [],
                }
                if not password_problem:
                    state['last_success'] = _now_iso()
            elif outcome.get('status') == 'error':
                state['last_result'] = {
                    'time': _now_iso(),
                    'trigger': 'login',
                    'ok': False,
                    'message': "%s: %s" % (outcome.get('username'), outcome.get('detail') or _("failed")),
                    'total': 1,
                    'created': [], 'existing': [], 'skipped': [],
                    'failed': ["%s (%s)" % (outcome.get('username'), outcome.get('detail') or _("failed"))],
                }
            else:
                outcome = None

            # Persist state on every automatic run so pending-password changes
            # and failure events are never lost.
            _write_state(state)
            return outcome
    except Exception as exc:
        # Absolute guarantee: local login must never fail because of LDAP sync.
        try:
            log.error("LDAP sync after local login failed for '%s': %s",
                      getattr(user, 'name', '?'), exc)
        except Exception:
            pass
        return None


def get_ldap_sync_context():
    state = _read_state()
    summary = _config_summary()
    eligible_count = 0
    try:
        for user in ub.session.query(ub.User).all():
            if _eligible_local_user(user):
                eligible_count += 1
    except Exception as exc:
        log.warning("Could not count local accounts for LDAP sync page: %s", exc)
    return {
        'sync_state': state,
        'ldap': summary,
        'ldap_login_enabled': _ldap_login_enabled(),
        'local_eligible_count': eligible_count,
        'state_path': _state_path(),
    }


@ldap_sync.route('/admin/ldap-sync', methods=['GET'])
@user_login_required
@admin_required
def ldap_sync_page():
    ctx = get_ldap_sync_context()
    return render_title_template(
        'cwa_ldap_sync.html',
        title=_("LDAP Sync"),
        page="cwa-ldap-sync",
        sync_state=ctx['sync_state'],
        ldap=ctx['ldap'],
        ldap_login_enabled=ctx['ldap_login_enabled'],
        local_eligible_count=ctx['local_eligible_count'],
        state_path=ctx['state_path'],
    )


@ldap_sync.route('/admin/ldap-sync/settings', methods=['POST'])
@user_login_required
@admin_required
def save_ldap_sync_settings():
    with _state_lock:
        state = _read_state()
        state['auto_provision'] = 'auto_provision' in request.form
        state['sync_password'] = 'sync_password' in request.form
        _add_event(state, 'info',
                   "Settings saved: auto_provision=%s sync_password=%s" %
                   (state['auto_provision'], state['sync_password']))
        _write_state(state)
    flash(_("LDAP sync settings saved."), category="success")
    return redirect(url_for('ldap_sync.ldap_sync_page'))


@ldap_sync.route('/admin/ldap-sync/run', methods=['POST'])
@user_login_required
@admin_required
def run_ldap_sync():
    result = run_batch_sync()
    if result.get('ok'):
        category = "success" if result.get('created') else "info"
        flash(result.get('message') or _("LDAP sync completed."), category=category)
    else:
        flash(result.get('message') or _("LDAP sync failed."), category="error")
    return redirect(url_for('ldap_sync.ldap_sync_page'))
