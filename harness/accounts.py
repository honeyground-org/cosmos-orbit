"""Accounts: one person's several Claude accounts, switched by changing Claude Code's own sign-in, with no proxy.

Why (2026-11-30): a multi-account proxy (teamclaude) was put in front of Claude Code by adding
`env.ANTHROPIC_BASE_URL=http://127.0.0.1:3456` to ~/.claude/settings.json. Every running session read that change, and
Claude Code 2.1.332 refuses Code Mode when requests go "through a gateway or proxy" (its Code Mode check, reason
`provider`). A session that started in Code Mode has one tool, the script runner, so from 10:15 every call in such a
session came back "Nothing ran. Code Mode (experimental) is no longer allowed in this session" (11 refusals in one
session), and a session started after that never had Code Mode. The proxy existed to move between accounts when one
reaches its limit. Orbit does that here without standing in the request path: Claude Code keeps talking to Anthropic
directly, and what changes is which account it is signed in to.

Where Claude Code keeps its sign-in (measured on 2.1.332, macOS): a keychain item, service `Claude Code-credentials`
(with `-<first 8 hex of sha256(config dir)>` when CLAUDE_CONFIG_DIR is set), account $USER, holding JSON whose
`claudeAiOauth` is the sign-in (access and refresh token, expiry, scopes, accountUuid, organizationUuid) next to other
keys (`mcpOAuth`: MCP servers' sign-ins, kept as they are). The profile it shows is `oauthAccount` in ~/.claude.json.
A running session reads the keychain again once its 30-second cache is older (`gCn=30000`), so a switch reaches every
open session within half a minute, as a /login in another window does; Code Mode is untouched, because the requests
still go to Anthropic with Claude Code's own OAuth sign-in.

What Orbit keeps: accounts.json in its home (who each account is, its profile, priority, on/off and the usage last
read; never a token), and each account's sign-in in the user's keychain under `cosmos-orbit-account-<accountUuid>`.
The account Claude Code is signed in to right now is always the one in Claude Code's own item: Orbit never renews its
token (Claude Code does), and before switching away it copies that item's sign-in back into the account's slot, so the
freshest tokens are never lost. Only accounts Claude Code is not using are renewed by Orbit, when it needs their usage.

Adding an account runs Claude Code's own `claude auth login` with CLAUDE_CONFIG_DIR set to a private folder: the
browser sign-in is Claude Code's, the result lands in a separate keychain item, Orbit moves it into its slot and
deletes that item and the folder. Claude Code's current sign-in is not touched.

Usage comes from Anthropic's `/api/oauth/usage` (what /usage shows: the 5-hour and the weekly utilization with their
reset times), read with each account's own token; reading it costs no usage. Switching by itself (`account auto on`,
the default) happens when the account in use reaches the threshold (98% by default, as the proxy did) of its 5-hour
or weekly window, or stops at its limit: the next account is the one with room whose weekly window resets soonest,
lower priority numbers first. It never happens on a per-minute rate limit, and not twice within SWITCH_GAP.
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

FILE = 'accounts.json'
SLOT = 'cosmos-orbit-account-'
LIVE_SERVICE = 'Claude Code-credentials'
USAGE_URL = 'https://api.anthropic.com/api/oauth/usage'
PROFILE_URL = 'https://api.anthropic.com/api/oauth/profile'
TOKEN_URL = 'https://platform.claude.com/v1/oauth/token'
CLIENT_ID = '9d1c250a-e61b-44d9-88ed-5944d1962f5e'      # Claude Code's own OAuth client
BETA = 'oauth-2025-04-20'
AGENT = 'cosmos-orbit'
THRESHOLD = 0.98
NEAR = 0.90
PROBE_LIVE = 300           # seconds between two reads of the account in use
PROBE_LIVE_NEAR = 60       # ... once it is past NEAR
PROBE_IDLE = 1800          # the accounts not in use, for the list
FRESH = 300                # usage older than this is read again before a switch is decided on it
SWITCH_GAP = 120           # no two automatic switches closer than this
STDIN_LIMIT = 4000         # `security -i` takes one command line up to about 4 KB (Claude Code: 4032)
KEEP_SWITCHES = 20
LOCK = 'accounts'


class AccountError(ValueError):
    pass


# ---------------------------------------------------------------- the keychain

def _user(environ=None):
    environ = os.environ if environ is None else environ
    name = environ.get('USER') or ''
    return name if re.fullmatch(r'[a-zA-Z0-9._-]+', name) else 'claude-code-user'


class Keychain:
    """The user's macOS keychain through `security`. A secret goes in on stdin when it fits (not visible to `ps`);
    a longer one goes as an argument, as Claude Code itself does for its own item."""

    def __init__(self, runner=None, environ=None):
        self.runner = runner or subprocess.run
        self.environ = environ

    def read(self, service):
        done = self.runner(['security', 'find-generic-password', '-a', _user(self.environ), '-s', service, '-w'],
                           capture_output=True, text=True, timeout=10)
        if done.returncode == 44:
            return None
        if done.returncode != 0:
            raise AccountError('the keychain did not answer for %s (%s)' % (service, (done.stderr or '').strip()[:160]
                                                                            or done.returncode))
        return done.stdout.rstrip('\n')

    def write(self, service, text):
        hexed = text.encode('ascii').hex()
        line = 'add-generic-password -U -a "%s" -s "%s" -X "%s"\n' % (_user(self.environ), service, hexed)
        if len(line) <= STDIN_LIMIT:
            done = self.runner(['security', '-i'], input=line, capture_output=True, text=True, timeout=15)
        else:
            done = self.runner(['security', 'add-generic-password', '-U', '-a', _user(self.environ), '-s', service,
                                '-X', hexed], capture_output=True, text=True, timeout=15)
        if done.returncode != 0 or (done.stderr or '').strip():
            raise AccountError('the keychain did not take %s (%s)' % (service, (done.stderr or '').strip()[:160]
                                                                      or done.returncode))
        if self.read(service) != text:
            raise AccountError('%s was written but does not read back the same' % service)

    def delete(self, service):
        done = self.runner(['security', 'delete-generic-password', '-a', _user(self.environ), '-s', service],
                           capture_output=True, text=True, timeout=10)
        return done.returncode == 0


KEYCHAIN = None


def keychain():
    global KEYCHAIN
    if KEYCHAIN is None:
        KEYCHAIN = Keychain()
    return KEYCHAIN


# ---------------------------------------------------------------- Claude Code's own sign-in

def config_dir(environ=None):
    environ = os.environ if environ is None else environ
    value = environ.get('CLAUDE_CONFIG_DIR')
    return unicodedata.normalize('NFC', value) if value else str(Path.home() / '.claude')


def live_service(environ=None):
    """The keychain service Claude Code reads its sign-in from (2.1.332: `$4` with the `-credentials` suffix)."""
    environ = os.environ if environ is None else environ
    secure = environ.get('CLAUDE_SECURESTORAGE_CONFIG_DIR')
    plain = (not secure) if secure is not None else not environ.get('CLAUDE_CONFIG_DIR')
    if plain:
        return LIVE_SERVICE
    base = unicodedata.normalize('NFC', secure) if secure is not None else config_dir(environ)
    return '%s-%s' % (LIVE_SERVICE, hashlib.sha256(base.encode('utf-8')).hexdigest()[:8])


def claude_json(environ=None):
    environ = os.environ if environ is None else environ
    value = environ.get('CLAUDE_CONFIG_DIR')
    return Path(value) / '.claude.json' if value else Path.home() / '.claude.json'


def read_live(environ=None):
    """(the whole item as a dict, its claudeAiOauth) or (None, None) when Claude Code is not signed in here."""
    text = keychain().read(live_service(environ))
    if not text:
        return None, None
    try:
        data = json.loads(text)
    except ValueError as error:
        raise AccountError("Claude Code's sign-in item does not read as JSON (%s); nothing was changed" % error)
    oauth = data.get('claudeAiOauth') if isinstance(data, dict) else None
    return data, (oauth if isinstance(oauth, dict) and oauth.get('refreshToken') else None)


def _profile(environ=None):
    try:
        found = json.loads(claude_json(environ).read_text(encoding='utf-8')).get('oauthAccount')
    except (OSError, ValueError, AttributeError):
        return None
    return found if isinstance(found, dict) else None


def _write_profile(profile, environ=None):
    """Put an account's profile into ~/.claude.json, everything else as it is (atomic replace, same mode)."""
    path = claude_json(environ)
    for _ in range(20):                                # Claude Code saves through a lock of its own: let it finish
        if not Path(str(path) + '.lock').exists():
            break
        time.sleep(0.1)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise AccountError('%s could not be read (%s): the profile was not changed' % (path, error))
    data['oauthAccount'] = profile
    mode = path.stat().st_mode & 0o777
    fd, temp = tempfile.mkstemp(prefix='.claude.json.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
        os.chmod(temp, mode)
        os.replace(temp, str(path))
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- Orbit's record

def _path(store):
    return Path(store.home) / FILE


def load(store):
    try:
        data = json.loads(_path(store).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    data.setdefault('accounts', {})
    data.setdefault('auto', True)
    data.setdefault('threshold', THRESHOLD)
    data.setdefault('switches', [])
    return data


def save(store, data):
    path = _path(store)
    fd, temp = tempfile.mkstemp(prefix='.accounts.', dir=str(path.parent))
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False, sort_keys=True)
    os.chmod(temp, 0o600)
    os.replace(temp, str(path))


def slot_read(uuid):
    text = keychain().read(SLOT + uuid)
    try:
        oauth = json.loads(text) if text else None
    except ValueError:
        oauth = None
    return oauth if isinstance(oauth, dict) and oauth.get('refreshToken') else None


def slot_write(uuid, oauth):
    keychain().write(SLOT + uuid, json.dumps(oauth, separators=(',', ':'), sort_keys=True))


def _entry(data, uuid, oauth=None, profile=None, source=None, at=None):
    entry = data['accounts'].setdefault(uuid, {'uuid': uuid, 'priority': 100, 'disabled': False,
                                               'added_at': _iso(at), 'source': source or 'import'})
    profile = profile if isinstance(profile, dict) and profile.get('accountUuid') == uuid else None
    if profile:
        entry['profile'] = profile
        entry['email'] = profile.get('emailAddress') or entry.get('email')
        entry['org_uuid'] = profile.get('organizationUuid') or entry.get('org_uuid')
        entry['org_name'] = profile.get('organizationName') or entry.get('org_name')
        entry['org_type'] = profile.get('organizationType') or entry.get('org_type')
    if oauth:
        entry['org_uuid'] = oauth.get('organizationUuid') or entry.get('org_uuid')
        entry['tier'] = oauth.get('rateLimitTier') or entry.get('tier')
        entry['subscription'] = oauth.get('subscriptionType') or entry.get('subscription')
    return entry


def _iso(at=None):
    return datetime.datetime.fromtimestamp(time.time() if at is None else at, datetime.timezone.utc).isoformat()


def _identity(oauth, environ=None):
    """The accountUuid a sign-in belongs to: written in it by Claude Code, else its profile, else asked of Anthropic."""
    if oauth.get('accountUuid'):
        return oauth['accountUuid'], None
    profile = _profile(environ)
    found = fetch_profile(oauth.get('accessToken')) if oauth.get('accessToken') else None
    if found:
        return found['accountUuid'], (profile if (profile or {}).get('accountUuid') == found['accountUuid'] else found)
    raise AccountError('this sign-in does not say which account it is, and its profile could not be read')


def capture(store, data, environ=None, at=None, source='captured'):
    """Copy Claude Code's current sign-in into its account's slot (adding the account when Orbit did not know it),
    so switching away never loses it. Returns its accountUuid, or None when Claude Code is not signed in."""
    _, oauth = read_live(environ)
    if not oauth:
        return None
    uuid, profile = _identity(oauth, environ)
    slot_write(uuid, oauth)
    _entry(data, uuid, oauth, profile or _profile(environ), source, at)
    return uuid


def live_uuid(environ=None):
    try:
        _, oauth = read_live(environ)
    except AccountError:
        return None
    if not oauth:
        return None
    if oauth.get('accountUuid'):
        return oauth['accountUuid']
    profile = _profile(environ)
    return (profile or {}).get('accountUuid')


# ---------------------------------------------------------------- Anthropic's endpoints

def _request(url, token=None, body=None, timeout=15):
    headers = {'Accept': 'application/json', 'User-Agent': AGENT}
    if token:
        headers.update({'Authorization': 'Bearer ' + token, 'anthropic-beta': BETA})
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method='POST' if body is not None else 'GET')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return answer.status, json.loads(answer.read().decode('utf-8') or 'null')
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read().decode('utf-8') or 'null')
        except ValueError:
            detail = None
        return error.code, detail
    except (urllib.error.URLError, OSError, ValueError) as error:
        return 0, {'error': str(error)[:200]}


FETCH = _request


def fetch_profile(token):
    status, body = FETCH(PROFILE_URL, token)
    if status != 200 or not isinstance(body, dict):
        return None
    account, org = body.get('account') or {}, body.get('organization') or {}
    if not account.get('uuid'):
        return None
    return {'accountUuid': account['uuid'], 'emailAddress': account.get('email_address') or account.get('email'),
            'displayName': account.get('display_name'), 'organizationUuid': org.get('uuid'),
            'organizationName': org.get('name'), 'organizationType': org.get('organization_type'),
            'organizationRateLimitTier': org.get('rate_limit_tier')}


def renew(oauth):
    """A new token pair for a sign-in Claude Code is not using. The old refresh token may stop working: the caller
    writes the result into the slot before anything else."""
    status, body = FETCH(TOKEN_URL, body={'grant_type': 'refresh_token', 'refresh_token': oauth['refreshToken'],
                                          'client_id': CLIENT_ID})
    if status != 200 or not isinstance(body, dict) or not body.get('access_token'):
        message = (body or {}).get('error_description') or (body or {}).get('error') if isinstance(body, dict) else None
        raise AccountError('renewing the sign-in was refused (%s%s): sign in again with `account add`'
                           % (status or 'no answer', ', ' + str(message)[:120] if message else ''))
    fresh = dict(oauth, accessToken=body['access_token'],
                 refreshToken=body.get('refresh_token') or oauth['refreshToken'],
                 expiresAt=int((time.time() + int(body.get('expires_in') or 3600)) * 1000))
    if body.get('scope'):
        fresh['scopes'] = body['scope'].split()
    return fresh


def _window(raw):
    if not isinstance(raw, dict) or raw.get('utilization') is None:
        return None
    resets = raw.get('resets_at')
    try:
        stamp = datetime.datetime.fromisoformat(str(resets).replace('Z', '+00:00')).timestamp() if resets else None
    except ValueError:
        stamp = None
    return {'pct': float(raw['utilization']), 'resets_at': stamp}


def read_usage(token, at=None):
    status, body = FETCH(USAGE_URL, token)
    if status != 200 or not isinstance(body, dict):
        reason = (body or {}).get('error') if isinstance(body, dict) else None
        if isinstance(reason, dict):
            reason = reason.get('message') or reason.get('type')
        raise AccountError('usage was not read (%s%s)' % (status or 'no answer', ', ' + str(reason)[:120] if reason else ''))
    usage = {'five_hour': _window(body.get('five_hour')), 'seven_day': _window(body.get('seven_day')),
             'at': time.time() if at is None else at}
    scoped = [dict(_window({'utilization': row.get('percent'), 'resets_at': row.get('resets_at')}) or {},
                   name=((row.get('scope') or {}).get('model') or {}).get('display_name'))
              for row in body.get('limits') or [] if isinstance(row, dict) and row.get('kind') == 'weekly_scoped']
    if scoped:
        usage['scoped'] = [row for row in scoped if row.get('name')]
    return usage


# ---------------------------------------------------------------- usage, and which account has room

def _now_pct(window, at):
    if not window:
        return None
    if window.get('resets_at') and window['resets_at'] <= at:
        return 0.0                                      # that window has reset since it was read
    return window['pct']


def over(entry, threshold, at=None):
    """Whether an account's last reading is at the threshold in its 5-hour or weekly window (False when unknown)."""
    at = time.time() if at is None else at
    usage = entry.get('usage') or {}
    return any((_now_pct(usage.get(name), at) or 0) >= threshold * 100 for name in ('five_hour', 'seven_day'))


def has_room(entry, threshold, at=None):
    at = time.time() if at is None else at
    usage = entry.get('usage') or {}
    if entry.get('disabled') or entry.get('probe_error') or not usage:
        return False
    if (entry.get('exhausted_until') or 0) > at:
        return False
    return all(_now_pct(usage.get(name), at) is not None for name in ('five_hour', 'seven_day')) \
        and not over(entry, threshold, at)


def token_for(data, uuid, live, environ=None, at=None):
    """An access token to read an account's usage with. The account in use: Claude Code's own token, never renewed
    here (None while expired: Claude Code renews it on its next request). Any other: its slot, renewed when due."""
    at = time.time() if at is None else at
    if uuid == live:
        _, oauth = read_live(environ)
        if oauth and (oauth.get('expiresAt') or 0) / 1000 > at + 30:
            return oauth.get('accessToken')
        return None
    oauth = slot_read(uuid)
    if not oauth:
        raise AccountError('its sign-in is not in the keychain (cosmos-orbit account add to sign in again)')
    if (oauth.get('expiresAt') or 0) / 1000 > at + 60:
        return oauth['accessToken']
    fresh = renew(oauth)
    slot_write(uuid, fresh)
    return fresh['accessToken']


def probe(store, data, uuids=None, environ=None, at=None, force=False, live=None):
    """Read usage for the given accounts (default: all) whose reading is due. Returns the ones read."""
    at = time.time() if at is None else at
    live = live_uuid(environ) if live is None else live
    read = []
    for uuid in list(uuids if uuids is not None else data['accounts']):
        entry = data['accounts'].get(uuid)
        if not entry:
            continue
        last = (entry.get('usage') or {}).get('at') or entry.get('probed_at') or 0
        gap = PROBE_IDLE
        if uuid == live:
            gap = PROBE_LIVE_NEAR if over(entry, NEAR, at) else PROBE_LIVE
        if not force and at - last < gap:
            continue
        entry['probed_at'] = at
        try:
            token = token_for(data, uuid, live, environ, at)
            if not token:
                entry['probe_error'] = 'its token is being renewed by Claude Code'
                continue
            entry['usage'] = read_usage(token, at)
            entry.pop('probe_error', None)
            read.append(uuid)
        except AccountError as error:
            entry['probe_error'] = str(error)
    return read


def pick(data, exclude, threshold, at=None):
    """The account to switch to: room in both windows, then lower priority number, then the weekly window that
    resets soonest, then the less used 5-hour window."""
    at = time.time() if at is None else at
    rows = [entry for uuid, entry in data['accounts'].items() if uuid != exclude and has_room(entry, threshold, at)]
    if not rows:
        return None
    far = at + 8 * 86400

    def order(entry):
        usage = entry['usage']
        week = usage.get('seven_day') or {}
        return (entry.get('priority', 100), week.get('resets_at') or far, _now_pct(usage.get('five_hour'), at) or 0)
    return sorted(rows, key=order)[0]


# ---------------------------------------------------------------- the switch

def switch(store, target, why='manual', environ=None, at=None, data=None):
    """Sign Claude Code in to `target` (an accountUuid): copy the current sign-in back into its slot, put the
    target's into Claude Code's item (its other keys as they are), read it back, then its profile into
    ~/.claude.json. Every open session uses it within 30 seconds."""
    at = time.time() if at is None else at
    own = data is None
    data = load(store) if own else data
    entry = data['accounts'].get(target)
    if not entry:
        raise AccountError('no account %s in Orbit' % target)
    item, _ = read_live(environ)
    current = capture(store, data, environ, at)
    if current == target:
        if own:
            save(store, data)
        return {'switched': False, 'to': target, 'email': entry.get('email'), 'why': 'already signed in to it'}
    oauth = slot_read(target)
    if not oauth:
        raise AccountError('the sign-in of %s is not in the keychain: cosmos-orbit account add' % (entry.get('email') or target))
    oauth = dict(oauth, accountUuid=target)
    if entry.get('org_uuid'):
        oauth.setdefault('organizationUuid', entry['org_uuid'])
    item = dict(item or {})
    item['claudeAiOauth'] = oauth
    keychain().write(live_service(environ), json.dumps(item, separators=(',', ':')))
    _, back = read_live(environ)
    if not back or back.get('accountUuid') != target or back.get('refreshToken') != oauth['refreshToken']:
        raise AccountError("Claude Code's sign-in item does not read back as %s" % (entry.get('email') or target))
    profile_note = ''
    if entry.get('profile'):
        try:
            _write_profile(entry['profile'], environ)
        except (AccountError, OSError) as error:
            profile_note = 'the profile in ~/.claude.json was not changed (%s); Claude Code fills it on its next ' \
                           'renewal' % error
    record = {'at': _iso(at), 'from': current, 'to': target, 'why': why}
    data['switches'] = (data.get('switches') or [])[-(KEEP_SWITCHES - 1):] + [record]
    data['last_switch_at'] = at
    if own:
        save(store, data)
    _tell_routes(store, target, at)
    return dict(record, switched=True, email=entry.get('email'), from_email=(data['accounts'].get(current) or {}).get(
        'email'), note=profile_note)


def _tell_routes(store, uuid, at):
    """A limit read before this switch belongs to the account left: the route guard takes a newer sign-in as the
    end of it (routes._after_auth), as it does a /login."""
    from . import routes
    store.preference(routes.AUTH_KEY + 'claude', json.dumps({'id': 'orbit-account:%s:%d' % (uuid, at), 'seen_at': at}))


def _locked(store, work):
    try:
        with store.lock(LOCK, timeout=5):
            return work()
    except RuntimeError:
        raise AccountError('another account change is running; try again in a moment')


# ---------------------------------------------------------------- automatic switching

def rotate(store, why, environ=None, at=None, exhausted=None):
    """Switch to the account with room when the one in use has none. `exhausted`: the account in use stopped at its
    limit (until when, epoch seconds or None). Returns the switch, or a dict saying why not."""
    at = time.time() if at is None else at

    def work():
        data = load(store)
        if not data.get('auto', True):
            return {'switched': False, 'why': 'automatic switching is off'}
        live = live_uuid(environ)
        if not live:
            return {'switched': False, 'why': 'Claude Code is not signed in'}
        others = [u for u, e in data['accounts'].items() if u != live and not e.get('disabled')]
        if not others:
            return {'switched': False, 'why': 'no other account in Orbit'}
        if not exhausted and at - (data.get('last_switch_at') or 0) < SWITCH_GAP:
            return {'switched': False, 'why': 'switched less than %d seconds ago' % SWITCH_GAP}
        if live in data['accounts'] and exhausted is not None:
            data['accounts'][live]['exhausted_until'] = exhausted or at + 3600
        stale = [u for u in others if at - ((data['accounts'][u].get('usage') or {}).get('at') or 0) > FRESH]
        probe(store, data, stale, environ, at, force=True, live=live)
        chosen = pick(data, live, data.get('threshold', THRESHOLD), at)
        if not chosen:
            save(store, data)
            return {'switched': False, 'why': 'no other account has room'}
        result = switch(store, chosen['uuid'], why, environ, at, data=data)
        save(store, data)
        return result
    return _locked(store, work)


def patrol(store, environ=None, at=None):
    """Orbit's round (every minute): read the account in use when due, and switch before it runs out."""
    at = time.time() if at is None else at
    data = load(store)
    if not data.get('auto', True) or len([e for e in data['accounts'].values() if not e.get('disabled')]) < 2:
        return None
    live = live_uuid(environ)
    if not live:
        return None
    if live not in data['accounts']:
        return None                                    # signed in to an account Orbit does not hold: the user's choice
    read = probe(store, data, [live], environ, at, live=live)
    probe(store, data, [u for u in data['accounts'] if u != live], environ, at, live=live)
    save(store, data)
    if read and over(data['accounts'][live], data.get('threshold', THRESHOLD), at):
        return rotate(store, 'threshold', environ, at)
    return None


def on_limit(store, limit, environ=None, at=None):
    """A session stopped at its usage limit on Claude Code's own account: switch now when another account has room
    (not for a per-minute rate limit, which passes by itself)."""
    kind = str((limit or {}).get('kind') or '')
    if not limit or limit.get('paid') or 'minute' in kind.lower():
        return None
    data = load(store)
    if not data.get('auto', True) or not data['accounts']:
        return None
    return rotate(store, 'limit', environ, at, exhausted=limit.get('resets_at') or 0)


# ---------------------------------------------------------------- adding accounts

def add_current(store, environ=None, at=None):
    def work():
        data = load(store)
        uuid = capture(store, data, environ, at, source='import')
        if not uuid:
            raise AccountError('Claude Code is not signed in here: sign in with /login (or cosmos-orbit account add)')
        save(store, data)
        return data['accounts'][uuid]
    return _locked(store, work)


def _login_env(folder, environ=None):
    env = dict(os.environ if environ is None else environ)
    for name in list(env):
        if name in ('ANTHROPIC_BASE_URL', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY', 'CLAUDECODE',
                    'CLAUDE_SECURESTORAGE_CONFIG_DIR') or name.startswith('CLAUDE_CODE_'):
            env.pop(name)
    env['CLAUDE_CONFIG_DIR'] = str(folder)
    return env


def add_login(store, email=None, environ=None, runner=None, at=None, which=None):
    """A new account through Claude Code's own browser sign-in, in a private config folder: Claude Code's current
    sign-in is not touched."""
    claude = (which or shutil.which)('claude')
    if not claude:
        raise AccountError('claude is not installed here')
    root = Path(store.home) / 'account-login'
    root.mkdir(mode=0o700, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='login-', dir=str(root)))
    env = _login_env(folder, environ)
    service = live_service(env)
    try:
        argv = [claude, 'auth', 'login', '--claudeai'] + (['--email', email] if email else [])
        done = (runner or subprocess.run)(argv, env=env)
        if getattr(done, 'returncode', 1) != 0:
            raise AccountError('the sign-in did not finish (claude auth login exit %s)' % getattr(done, 'returncode', '?'))
        text = keychain().read(service)
        try:
            oauth = (json.loads(text) if text else {}).get('claudeAiOauth')
        except ValueError:
            oauth = None
        if not isinstance(oauth, dict) or not oauth.get('refreshToken'):
            raise AccountError('the sign-in finished but left no Claude sign-in to keep')
        profile = _profile(env)
        uuid = oauth.get('accountUuid') or (profile or {}).get('accountUuid')
        if not uuid:
            raise AccountError('the sign-in does not say which account it is')

        def work():
            data = load(store)
            live = live_uuid(environ)
            if uuid != live:
                slot_write(uuid, oauth)                # the account in use keeps Claude Code's own copy as its truth
            entry = _entry(data, uuid, oauth, profile, 'login', at)
            save(store, data)
            return dict(entry, in_use=(uuid == live))
        return _locked(store, work)
    finally:
        keychain().delete(service)
        shutil.rmtree(str(folder), ignore_errors=True)


def add_teamclaude(store, path=None, environ=None, at=None):
    """The OAuth accounts a teamclaude proxy held (~/.config/teamclaude.json), so removing it loses none."""
    path = Path(path or Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'teamclaude.json')
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise AccountError('%s could not be read (%s)' % (path, error))

    def work():
        data = load(store)
        live = live_uuid(environ)
        taken = []
        for row in config.get('accounts') or []:
            if row.get('type') != 'oauth' or not row.get('refreshToken') or not row.get('accountUuid'):
                continue
            uuid = row['accountUuid']
            oauth = {'accessToken': row.get('accessToken'), 'refreshToken': row['refreshToken'],
                     'expiresAt': row.get('expiresAt') or 0, 'refreshTokenExpiresAt': row.get('refreshTokenExpiresAt'),
                     'scopes': ['user:inference', 'user:profile', 'user:sessions:claude_code', 'user:mcp_servers',
                                'user:file_upload'],
                     'subscriptionType': 'team' if row.get('organizationType') == 'claude_team' else None,
                     'rateLimitTier': row.get('rateLimitTier'), 'accountUuid': uuid,
                     'organizationUuid': row.get('orgUuid')}
            profile = {'accountUuid': uuid, 'emailAddress': row.get('name') if '@' in str(row.get('name')) else None,
                       'organizationUuid': row.get('orgUuid'), 'organizationName': row.get('orgName'),
                       'organizationType': row.get('organizationType'), 'seatTier': row.get('seatTier')}
            if uuid == live:
                capture(store, data, environ, at, source='teamclaude')
            else:
                slot_write(uuid, {k: v for k, v in oauth.items() if v is not None})
                entry = _entry(data, uuid, oauth, None if uuid in data['accounts'] and
                               data['accounts'][uuid].get('profile') else profile, 'teamclaude', at)
                entry.setdefault('email', profile['emailAddress'])
            if row.get('disabled'):
                data['accounts'][uuid]['disabled'] = True
            if isinstance(row.get('priority'), int):
                data['accounts'][uuid]['priority'] = row['priority']
            taken.append(uuid)
        save(store, data)
        return [data['accounts'][u] for u in taken]
    return _locked(store, work)


# ---------------------------------------------------------------- management

def find(data, name):
    """An account by its number in the list, its email (or the part before @), or the start of its uuid."""
    rows = ordered(data)
    name = (name or '').strip()
    if name.isdigit() and 1 <= int(name) <= len(rows):
        return rows[int(name) - 1]
    low = name.lower()
    hits = [e for e in rows if (e.get('email') or '').lower() == low] or \
           [e for e in rows if (e.get('email') or '').lower().split('@')[0] == low] or \
           [e for e in rows if e['uuid'].startswith(low)]
    if len(hits) != 1:
        raise AccountError('%s account matches %r: cosmos-orbit account list' % ('no' if not hits else 'more than one', name))
    return hits[0]


def ordered(data):
    return sorted(data['accounts'].values(), key=lambda e: (e.get('priority', 100), e.get('added_at') or '', e['uuid']))


def change(store, name, **fields):
    def work():
        data = load(store)
        entry = find(data, name)
        entry.update(fields)
        save(store, data)
        return entry
    return _locked(store, work)


def remove(store, name, environ=None):
    def work():
        data = load(store)
        entry = find(data, name)
        live = live_uuid(environ)
        keychain().delete(SLOT + entry['uuid'])
        del data['accounts'][entry['uuid']]
        save(store, data)
        return dict(entry, in_use=(entry['uuid'] == live))
    return _locked(store, work)


def settings(store, auto=None, threshold=None):
    def work():
        data = load(store)
        if auto is not None:
            data['auto'] = auto
        if threshold is not None:
            if not 0.5 <= threshold <= 1.0:
                raise AccountError('the threshold is a percentage between 50 and 100')
            data['threshold'] = threshold
        save(store, data)
        return data
    return _locked(store, work)


def manual_switch(store, name, environ=None, at=None):
    def work():
        data = load(store)
        entry = find(data, name)
        result = switch(store, entry['uuid'], 'manual', environ, at, data=data)
        save(store, data)
        return result
    return _locked(store, work)


# ---------------------------------------------------------------- what the user reads

def _clock(stamp, at):
    if not stamp:
        return '?'
    when = datetime.datetime.fromtimestamp(stamp)
    return when.strftime('%H:%M') if when.date() == datetime.datetime.fromtimestamp(at).date() else when.strftime('%m-%d %H:%M')


BAR = 18


def _span(seconds):
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return '%dd%dh' % (days, hours)
    if hours:
        return '%dh%02dm' % (hours, minutes)
    return '%dm' % minutes


def _bar(pct):
    filled = int(round(min(100.0, max(0.0, pct)) / 100 * BAR))
    return '[' + '█' * filled + '░' * (BAR - filled) + ']'


def _window_line(label, window, at):
    pct = _now_pct(window, at)
    if pct is None:
        return '    %-9s not read yet' % label
    resets = window.get('resets_at')
    when = ('  resets in %s (%s)' % (_span(resets - at), _clock(resets, at))) if resets and resets > at and pct > 0 else ''
    return '    %-9s %s %3d%%%s' % (label, _bar(pct), round(pct), when)


def _login_line(oauth, in_use, at):
    if not oauth:
        return '    Login     not in the keychain: sign in again (account add)'
    parts = []
    expires = (oauth.get('expiresAt') or 0) / 1000
    if in_use:
        parts.append('access token renewed by Claude Code' if expires <= at else
                     'access token valid %s (Claude Code renews it)' % _span(expires - at))
    else:
        parts.append('access token expired (Orbit renews it when it is needed)' if expires <= at else
                     'access token valid %s' % _span(expires - at))
    refresh = (oauth.get('refreshTokenExpiresAt') or 0) / 1000
    if refresh:
        parts.append('refresh token expires in %s (%s)' % (_span(refresh - at), datetime.datetime.fromtimestamp(
            refresh).strftime('%Y-%m-%d')) if refresh > at else 'refresh token expired: sign in again (account add)')
    return '    Login     ' + ' · '.join(parts)


def status_block(entry, number, live, at, environ=None):
    """One account the way the proxy's status showed it: who, plan, the two windows as bars with the time to their
    reset, the model-scoped weekly windows, the sign-in's state, and when usage was read."""
    in_use = entry['uuid'] == live
    plan = ' · '.join(x for x in (entry.get('org_name'), entry.get('subscription'),
                                 (entry.get('tier') or '').replace('default_claude_', '').replace('_', ' ')) if x)
    flags = []
    if in_use:
        flags.append('in use')
    if entry.get('disabled'):
        flags.append('off')
    if (entry.get('exhausted_until') or 0) > at:
        flags.append('at its limit until %s' % _clock(entry['exhausted_until'], at))
    lines = ['%s %d %s  %s · priority %d%s' % ('>' if in_use else ' ', number, entry.get('email') or entry['uuid'],
                                              plan or '?', entry.get('priority', 100),
                                              ('  [' + ', '.join(flags) + ']') if flags else '')]
    usage = entry.get('usage') or {}
    lines.append(_window_line('5-hour', usage.get('five_hour'), at))
    lines.append(_window_line('Weekly', usage.get('seven_day'), at))
    for row in usage.get('scoped') or []:
        lines.append(_window_line('%s wk' % row.get('name'), row, at))
    try:
        oauth = (read_live(environ)[1] if in_use else slot_read(entry['uuid']))
    except AccountError:
        oauth = None
    lines.append(_login_line(oauth, in_use, at))
    if entry.get('probe_error'):
        lines.append('    Usage     not read: %s' % entry['probe_error'])
    elif usage.get('at'):
        lines.append('    Read      %s ago' % _span(at - usage['at']))
    return '\n'.join(lines)


def list_text(store, environ=None, at=None, refresh=False, only=None):
    """`cosmos-orbit account` (every account) or `account status N` (one): the header, then each account's block."""
    at = time.time() if at is None else at
    from .attach import orbit_command
    orbit = orbit_command(store)

    def work():
        data = load(store)
        if data['accounts']:
            chosen = [find(data, only)['uuid']] if only else None
            probe(store, data, chosen, environ, at, force=refresh or bool(only), live=live_uuid(environ))
            save(store, data)
        return data
    data = _locked(store, work)
    live = live_uuid(environ)
    lines = ['Orbit accounts']
    profile = _profile(environ) or {}
    in_use = (data['accounts'].get(live) or {}).get('email') or profile.get('emailAddress') or live
    lines.append('In use       %s%s' % (in_use or 'nobody: Claude Code is not signed in',
                                        '' if not live or live in data['accounts'] else
                                        '  (not held by Orbit yet: %s account import)' % orbit))
    lines.append('Switch at    %d%% of the 5-hour or weekly window · automatic switching %s'
                 % (round(data.get('threshold', THRESHOLD) * 100), 'on' if data.get('auto', True) else 'off'))
    last = (data.get('switches') or [None])[-1]
    if last:
        name = lambda uuid: (data['accounts'].get(uuid) or {}).get('email') or (uuid or '?')[:8]  # noqa: E731
        lines.append('Last switch  %s  %s → %s (%s)' % (
            _clock(datetime.datetime.fromisoformat(last['at']).timestamp(), at), name(last.get('from')),
            name(last['to']), last.get('why')))
    if not data['accounts']:
        lines += ['', 'No accounts in Orbit yet. Add one: %s account add [--email ADDRESS] (browser sign-in) · take '
                      'the current sign-in: %s account import' % (orbit, orbit)]
        return '\n'.join(lines)
    for number, entry in enumerate(ordered(data), 1):
        if only and entry['uuid'] != find(data, only)['uuid']:
            continue
        lines += ['', status_block(entry, number, live, at, environ)]
    lines += ['', '%s account add [--email A] · import [--teamclaude] · switch N · status N · on|off N · priority N P · '
                  'remove N · auto on|off · threshold PCT · --refresh' % orbit]
    return '\n'.join(lines)


def switch_text(result):
    if not result.get('switched'):
        return 'Orbit: not switched — %s.' % result.get('why')
    text = 'Orbit: Claude Code is now signed in to %s (was %s). Open sessions use it within 30 seconds; Code Mode ' \
           'and Orbit go on as they were.' % (result.get('email') or result['to'][:8],
                                             result.get('from_email') or (result.get('from') or '?')[:8])
    return text + (' Note: ' + result['note'] if result.get('note') else '')


# ---------------------------------------------------------------- the flow around a switch

NOTE_KEY = 'account-told:'     # + session: the switch (its `at`) this session was told about, or was started after
PICKUP = 35                    # seconds: every open session has read the new sign-in (its 30-second cache) by then
NOTE_HOURS = 12


def _last(store):
    switches = load(store).get('switches') or []
    return switches[-1] if switches else None


def mark_seen(store, session):
    """A session that starts after a switch is on the new account from its start: nothing to tell it."""
    last = _last(store)
    if session and last:
        store.preference(NOTE_KEY + session, last['at'])


def prompt_note(store, payload, host, at=None):
    """Once per switch, the next prompt of a Claude Code session that was open across it hears what changed: the
    conversation goes on as it was, and the subagents and teammates run on the same sign-in (subagents.py lists the
    ones the limit stopped, with the call that resumes each)."""
    session = payload.get('session_id')
    if host != 'claude' or not session:
        return None
    last = _last(store)
    if not last or store.preference(NOTE_KEY + session) == last['at']:
        return None
    store.preference(NOTE_KEY + session, last['at'])
    at = time.time() if at is None else at
    when = datetime.datetime.fromisoformat(last['at']).timestamp()
    if at - when > NOTE_HOURS * 3600:
        return None
    data = load(store)
    name = lambda uuid: (data['accounts'].get(uuid) or {}).get('email') or (uuid or '?')[:8]  # noqa: E731
    why = {'limit': 'the account in use stopped at its usage limit', 'threshold': 'the account in use reached the '
           'switching threshold', 'manual': 'switched by the user'}.get(last.get('why'), last.get('why') or '')
    return ("[orbit] Claude Code's sign-in changed at %s: %s → %s (%s). This session goes on on the new account with its "
            'conversation as it was; nothing restarts (Claude Code reads the sign-in again within 30 seconds). Its '
            'subagents and teammates run on the same sign-in; any the usage limit stopped are listed with the call that '
            'resumes them.' % (_clock(when, at), name(last.get('from')), name(last['to']), why))


def switched_after(store, stamp, at=None):
    """Whether Orbit switched the sign-in after `stamp` (a session's last hook) and every session has read it by
    now: a session that stopped at the limit before that switch can be continued at once (patrol)."""
    at = time.time() if at is None else at
    last = load(store).get('last_switch_at') or 0
    try:
        seen = datetime.datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return False
    return last > seen and at - last >= PICKUP
