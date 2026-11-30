#!/usr/bin/env python3
"""Model-free check: several Claude accounts switched by changing Claude Code's own sign-in, with no proxy
(§accounts.py), and a session whose every tool is refused is not sent back to work (§blocked.py).

Why (measured 2026-11-30, Claude Code 2.1.332): a multi-account proxy was put in front of Claude Code through
`env.ANTHROPIC_BASE_URL` in ~/.claude/settings.json; every open session read it, Claude Code withdrew Code Mode from
the sessions that had it ("it isn't offered yet through a gateway or proxy"), and Orbit's Stop guard kept sending such
a session back to the same refused call (11 refusals in a row). Orbit now holds the accounts itself and switches by
writing Claude Code's keychain item, and stops nudging a session the host refuses everything in. Replayed here with a
fake keychain and a fake Anthropic API (nothing reaches the real keychain or the network), through the real hook entry
point (attach.handle), the round (patrol.sweep) and the command line (cli.main):

  ① the keychain: a short secret goes on stdin (not in argv), a longer one as an argument; a missing item reads None
  ② where Claude Code's sign-in is: `Claude Code-credentials`, with the config folder's hash when one is set
  ③ import: the current sign-in is held (keychain slot), accounts.json carries no token
  ④ the status view: who is in use, plan, the 5-hour, weekly and per-model bars with the time to reset, the login
  ⑤ a switch to the account already in use changes nothing
  ⑥ add: Claude Code's own sign-in in a private folder (no proxy variables), Claude Code's sign-in untouched,
    the private item and folder removed
  ⑦ switch and back: the item's other keys kept, the freshest tokens of the account left kept, the profile,
    the record, the route guard told
  ⑧ which account: room in both windows, then priority, then the weekly reset that comes first
  ⑨ usage: the account in use is never renewed by Orbit; an idle one is renewed and saved; a refusal is shown
  ⑩ by itself: the round switches at the threshold, not twice within the gap, not when off, not with one account,
    not for an account Orbit does not hold, not when no account has room
  ⑪ at the limit: a session stopped at its limit is switched at its next prompt, the same words then go on, and every
    session open across the switch hears it once (one started after it does not); not on a per-minute or a paid limit
  ⑫ the round continues a session that stopped at its limit 35 seconds after a switch (not before; without a switch
    it waits for the reset)
  ⑬ teamclaude's accounts are taken over, the one in use from Claude Code's own (fresher) item
  ⑭ every tool refused: the Stop says so once per spell instead of sending it back, the round leaves it alone
  ⑮ the command line: account list / status / switch / auto / threshold / priority / on / off / remove / add
    without a terminal / --json without tokens, and the commands list

Fails (not crashes) on a checkout without harness/accounts.py or harness/blocked.py.
"""
import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
os.environ['ORBIT_MACHINE'] = 'off'   # the machine's room is checked with fixtures in verify_machine.py, never the host's memory here
for _name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_OFFLOAD', 'ORBIT_HANDOFF_AT', 'ORBIT_HANDOFF_MIDTURN', 'ORBIT_HANDOFF_CEILING',
              'ORBIT_PATROL', 'HARNESS_HOME', 'TMUX', 'TMUX_PANE', 'CMUX_PANEL_ID', 'CMUX_SURFACE_ID', 'CMUX_BUNDLED_CLI_PATH',
              'CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME',
              'COSMOS_ORBIT_ROUTE', 'COSMOS_ORBIT_ROUTE_FROM', 'ANTHROPIC_BASE_URL', 'CLAUDE_SECURESTORAGE_CONFIG_DIR'):
    os.environ.pop(_name, None)
from harness import attach, cli, patrol, routes, supervision, verifier, wake  # noqa: E402
from harness.store import Store  # noqa: E402
try:
    from harness import accounts  # noqa: E402
except ImportError as _error:
    accounts, MISSING_ACCOUNTS = None, repr(_error)
try:
    from harness import blocked  # noqa: E402
except ImportError as _error:
    blocked, MISSING_BLOCKED = None, repr(_error)

FAILED = []
NOW = time.time()
ORG = '0f0f0f0f-0000-4000-8000-000000000000'
A, B, C, D = ('0a0a0a0a-1111-4111-8111-aaaaaaaaaaaa', '0b0b0b0b-2222-4222-8222-bbbbbbbbbbbb',
              '0c0c0c0c-3333-4333-8333-cccccccccccc', '0d0d0d0d-4444-4444-8444-dddddddddddd')
EMAIL = {A: 'a@team.example', B: 'b@team.example', C: 'c@team.example', D: 'd@team.example'}
TMUX = {'kind': 'tmux', 'cli': 'tmux', 'target': '%7'}
EMPTY = '› Ask a follow-up question\n\n'
REFUSAL = ("Nothing ran. Code Mode (experimental) is no longer allowed in this session: it isn't offered yet through a "
           "gateway or proxy, or with Claude for Government. Start a new session to continue.")


def check(name, condition, detail=''):
    print(('  ok  ' if condition else '  FAIL') + ' ' + name + ((' — ' + str(detail)[:400]) if detail and not condition else ''))
    if not condition:
        FAILED.append(name)


def iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat().replace('+00:00', 'Z')


# ---------------------------------------------------------------- fakes

class FakeKeychain:
    """The user's keychain as a dict: what Orbit reads, writes and deletes, by service."""

    def __init__(self):
        self.items, self.log = {}, []

    def read(self, service):
        self.log.append(('read', service))
        return self.items.get(service)

    def write(self, service, text):
        self.log.append(('write', service))
        self.items[service] = text

    def delete(self, service):
        self.log.append(('delete', service))
        return self.items.pop(service, None) is not None


class FakeAPI:
    """Anthropic's usage, token and profile endpoints, keyed by the token they are called with."""

    def __init__(self):
        self.usage, self.renewals, self.profiles, self.calls = {}, {}, {}, []

    def __call__(self, url, token=None, body=None, timeout=15):
        self.calls.append((url, token, (body or {}).get('refresh_token')))
        if url == accounts.USAGE_URL:
            return self.usage.get(token, (401, {'error': {'type': 'authentication_error', 'message': 'invalid token'}}))
        if url == accounts.TOKEN_URL:
            return self.renewals.get((body or {}).get('refresh_token'), (400, {'error': 'invalid_grant'}))
        if url == accounts.PROFILE_URL:
            return self.profiles.get(token, (401, None))
        return 0, {'error': 'unexpected url ' + url}

    def renewed(self):
        return [c for c in self.calls if c[0] == accounts.TOKEN_URL]


def usage_body(five, week, five_in=3 * 3600, week_in=3 * 86400, at=None):
    at = NOW if at is None else at
    return 200, {'five_hour': {'utilization': five, 'resets_at': iso(at + five_in)},
                 'seven_day': {'utilization': week, 'resets_at': iso(at + week_in)},
                 'limits': [{'kind': 'weekly_scoped', 'percent': 12.0, 'resets_at': iso(at + week_in),
                             'scope': {'model': {'display_name': 'Opus'}}},
                            {'kind': 'five_hour', 'percent': five}]}


def oauth(uuid, access, refresh, expires_in=3600, uuid_in=True):
    row = {'accessToken': access, 'refreshToken': refresh, 'expiresAt': int((NOW + expires_in) * 1000),
           'refreshTokenExpiresAt': int((NOW + 300 * 86400) * 1000),
           'scopes': ['user:inference', 'user:profile', 'user:sessions:claude_code'], 'subscriptionType': 'team',
           'subscriptionTypeSource': 'profile', 'rateLimitTier': 'default_claude_max_5x', 'organizationUuid': ORG}
    if uuid_in:
        row['accountUuid'] = uuid
    return row


def profile(uuid):
    return {'accountUuid': uuid, 'emailAddress': EMAIL[uuid], 'organizationUuid': ORG, 'organizationName': 'Team Org',
            'organizationType': 'claude_team', 'seatTier': 'team_premium'}


MCP = {'figma': {'serverName': 'figma', 'accessToken': 'mcp-secret', 'expiresAt': 0}}


class World:
    """One temporary Orbit home, Claude Code folder, keychain and API. Claude Code is signed in to A."""

    def __init__(self, base, name):
        self.base = base / name
        self.base.mkdir()
        self.config = self.base / 'claude'
        self.config.mkdir()
        os.environ['CLAUDE_CONFIG_DIR'] = str(self.config)
        self.store = Store(self.base / 'home')
        self.keychain, self.api = FakeKeychain(), FakeAPI()
        accounts.KEYCHAIN, accounts.FETCH = self.keychain, self.api
        self.live = accounts.live_service()
        self.sign_in(oauth(A, 'tokA1', 'refA1'), profile(A))

    def sign_in(self, row, prof):
        self.keychain.items[self.live] = json.dumps({'claudeAiOauth': row, 'mcpOAuth': MCP})
        path = self.config / '.claude.json'
        path.write_text(json.dumps({'oauthAccount': prof, 'numStartups': 41, 'projects': {'/x': {'allowedTools': []}}}))
        os.chmod(path, 0o600)

    def item(self):
        return json.loads(self.keychain.items[self.live])

    def claude_json(self):
        return json.loads((self.config / '.claude.json').read_text())

    def slot(self, uuid):
        text = self.keychain.items.get(accounts.SLOT + uuid)
        return json.loads(text) if text else None

    def data(self):
        return accounts.load(self.store)

    def hold(self, uuid, row, **fields):
        """Orbit holds `uuid` with `row` in its slot (as `account add` leaves it)."""
        self.keychain.items[accounts.SLOT + uuid] = json.dumps(row)
        data = accounts.load(self.store)
        entry = accounts._entry(data, uuid, row, profile(uuid), 'login', time.time())   # added after A
        entry.update(fields)
        accounts.save(self.store, data)


def guarded():
    """Nothing in this check may reach the real keychain or the network."""
    real = subprocess.run

    def run(argv, *a, **k):
        if argv and str(argv[0]) == 'security':
            raise AssertionError('the real keychain was called: %r' % (argv[:3],))
        return real(argv, *a, **k)
    return patch.object(accounts.subprocess, 'run', run)


# ---------------------------------------------------------------- ① ② the keychain and Claude Code's item

def keychain_wrapper():
    print('① the keychain: secrets on stdin when they fit')
    calls, stored = [], {}

    def runner(argv, input=None, **_):
        calls.append((argv, input))
        if argv[:2] == ['security', '-i']:
            hexed = input.split('-X "')[1].split('"')[0]
            stored['x'] = bytes.fromhex(hexed).decode()
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        if argv[1] == 'add-generic-password':
            stored['x'] = bytes.fromhex(argv[argv.index('-X') + 1]).decode()
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        if argv[1] == 'find-generic-password':
            if 'x' not in stored:
                return SimpleNamespace(returncode=44, stdout='', stderr='not found')
            return SimpleNamespace(returncode=0, stdout=stored['x'] + '\n', stderr='')
        return SimpleNamespace(returncode=0, stdout='', stderr='')
    chain = accounts.Keychain(runner, {'USER': 'tester'})
    check('a missing item reads None', chain.read('svc') is None)
    chain.write('svc', '{"refreshToken":"short-secret"}')
    writes = [c for c in calls if c[0][1] in ('-i', 'add-generic-password')]
    check('a short secret goes on stdin: argv is `security -i`, the secret is in no argument',
          writes[-1][0] == ['security', '-i'] and 'short-secret' not in ' '.join(writes[-1][0])
          and 'short-secret'.encode().hex() in writes[-1][1], writes[-1][0])
    check('…and reads back the same', chain.read('svc') == '{"refreshToken":"short-secret"}')
    long_text = json.dumps({'refreshToken': 'r' * 2500})
    chain.write('svc', long_text)
    writes = [c for c in calls if c[0][1] in ('-i', 'add-generic-password')]
    check('a secret past the 4 KB line goes as an argument (as Claude Code does for its own item)',
          writes[-1][0][1] == 'add-generic-password' and chain.read('svc') == long_text, writes[-1][0][:3])

    print('② where Claude Code keeps its sign-in')
    check('no config folder: `Claude Code-credentials`', accounts.live_service({}) == 'Claude Code-credentials')
    folder = '/Users/x/.claude-work'
    check('CLAUDE_CONFIG_DIR: the service carries the first 8 hex of sha256(folder)',
          accounts.live_service({'CLAUDE_CONFIG_DIR': folder}) == 'Claude Code-credentials-'
          + hashlib.sha256(folder.encode()).hexdigest()[:8], accounts.live_service({'CLAUDE_CONFIG_DIR': folder}))


# ---------------------------------------------------------------- ③ ④ ⑤ import, status, no-op switch

def import_status(base):
    print('③ import: the current sign-in is held, no token in accounts.json')
    w = World(base, 'import')
    w.api.usage['tokA1'] = usage_body(27.0, 52.0)
    entry = accounts.add_current(w.store)
    data = w.data()
    check('A is held with its email, org and plan', entry['uuid'] == A and data['accounts'][A]['email'] == EMAIL[A]
          and data['accounts'][A]['org_name'] == 'Team Org' and data['accounts'][A]['subscription'] == 'team', entry)
    check('its sign-in is in the keychain slot', (w.slot(A) or {}).get('refreshToken') == 'refA1', w.slot(A))
    text = (Path(w.store.home) / accounts.FILE).read_text()
    check('accounts.json carries no token (access, refresh, MCP)', all(s not in text for s in ('tokA1', 'refA1',
                                                                                              'mcp-secret')))
    check('accounts.json is readable by the user only (0600)',
          (Path(w.store.home) / accounts.FILE).stat().st_mode & 0o777 == 0o600)

    print('④ the status view')
    out = accounts.list_text(w.store, refresh=True)
    check('the header: in use, the threshold, automatic switching', 'In use       a@team.example' in out
          and 'Switch at    98%' in out and 'automatic switching on' in out, out)
    check('the account: number, email, plan, tier, priority, in use', '> 1 a@team.example' in out
          and 'Team Org · team · max 5x · priority 100' in out and '[in use]' in out, out)
    check('the 5-hour and weekly windows as bars with the percentage and the time to reset',
          '5-hour    [' in out and ' 27%  resets in 2h59m' in out and 'Weekly    [' in out and ' 52%  resets in 2d23h' in out,
          out)
    check('the per-model weekly window', 'Opus wk' in out and '12%' in out, out)
    check('the login: the access token Claude Code renews, the refresh token expiry',
          'access token valid' in out and '(Claude Code renews it)' in out and 'refresh token expires in' in out, out)
    check('when usage was read', 'Read      0m ago' in out, out)
    one = accounts.list_text(w.store, only='1')
    check('status 1: the same block for that account', '> 1 a@team.example' in one and '27%' in one, one)
    try:
        accounts.list_text(w.store, only='nobody@x')
        check('an unknown account is refused', False)
    except accounts.AccountError as error:
        check('an unknown account is refused, naming the list', 'account list' in str(error), error)

    print('⑤ a switch to the account in use changes nothing')
    before = w.keychain.items[w.live]
    result = accounts.manual_switch(w.store, '1')
    check('not switched: already signed in to it', result['switched'] is False and 'already' in result['why'], result)
    check('Claude Code\'s item and the record are as they were', w.keychain.items[w.live] == before
          and not w.data()['switches'], w.data()['switches'])
    return w


# ---------------------------------------------------------------- ⑥ ⑦ add, switch

def add_and_switch(base):
    print('⑥ add: Claude Code\'s own sign-in in a private folder')
    w = World(base, 'add')
    accounts.add_current(w.store)
    seen = {}

    def runner(argv, env=None, **_):
        seen.update(argv=argv, env=dict(env))
        folder = Path(env['CLAUDE_CONFIG_DIR'])
        w.keychain.items[accounts.live_service(env)] = json.dumps({'claudeAiOauth': oauth(B, 'tokB1', 'refB1')})
        (folder / '.claude.json').write_text(json.dumps({'oauthAccount': profile(B)}))
        return SimpleNamespace(returncode=0)
    environ = dict(os.environ, ANTHROPIC_BASE_URL='http://127.0.0.1:3456', CLAUDE_CODE_SESSION_ID='s-1', CLAUDECODE='1')
    entry = accounts.add_login(w.store, 'b@team.example', environ=environ, runner=runner, which=lambda _: '/bin/claude')
    folder = Path(seen['env']['CLAUDE_CONFIG_DIR'])
    check('claude auth login --claudeai --email, in a folder under Orbit\'s home',
          seen['argv'] == ['/bin/claude', 'auth', 'login', '--claudeai', '--email', 'b@team.example']
          and str(folder).startswith(str(Path(w.store.home) / 'account-login')), seen.get('argv'))
    check('no proxy or session variable reaches the sign-in', not any(
        k in seen['env'] for k in ('ANTHROPIC_BASE_URL', 'CLAUDE_CODE_SESSION_ID', 'CLAUDECODE')), sorted(seen['env']))
    check('B is held: slot written, email from its profile, not in use', (w.slot(B) or {}).get('refreshToken') == 'refB1'
          and w.data()['accounts'][B]['email'] == EMAIL[B] and entry.get('in_use') is False, entry)
    check('the private keychain item and folder are gone', accounts.live_service(seen['env']) not in w.keychain.items
          and not folder.exists())
    check('Claude Code\'s own sign-in is untouched (still A)', w.item()['claudeAiOauth']['refreshToken'] == 'refA1')

    print('⑦ switch to B and back')
    item = w.item()
    item['claudeAiOauth'].update(accessToken='tokA2', refreshToken='refA2')   # Claude Code renewed A meanwhile
    w.keychain.items[w.live] = json.dumps(item)
    t1 = NOW + 10
    result = accounts.manual_switch(w.store, 'b@team.example', at=t1)
    live = w.item()
    check('switched A → B, said with both emails', result['switched'] and result['from'] == A and result['to'] == B
          and 'now signed in to b@team.example (was a@team.example)' in accounts.switch_text(result), result)
    check('Claude Code\'s item holds B\'s sign-in, its MCP sign-ins as they were',
          live['claudeAiOauth']['refreshToken'] == 'refB1' and live['claudeAiOauth']['accountUuid'] == B
          and live['mcpOAuth'] == MCP, live['claudeAiOauth'].get('accountUuid'))
    check('A\'s slot got the fresher tokens Claude Code had renewed (refA2), so nothing is lost',
          (w.slot(A) or {}).get('refreshToken') == 'refA2', w.slot(A))
    cj = w.claude_json()
    check('~/.claude.json: B\'s profile, everything else kept, same mode', cj['oauthAccount']['accountUuid'] == B
          and cj['numStartups'] == 41 and cj['projects'] == {'/x': {'allowedTools': []}}
          and (w.config / '.claude.json').stat().st_mode & 0o777 == 0o600, cj.get('oauthAccount'))
    last = w.data()['switches'][-1]
    check('the switch is recorded (from, to, why)', last['from'] == A and last['to'] == B and last['why'] == 'manual', last)
    auth = json.loads(w.store.preference(routes.AUTH_KEY + 'claude') or '{}')
    check('the route guard is told: a limit read before the switch belongs to the account left',
          auth.get('seen_at') == t1 and routes._after_auth(w.store, 'claude', {'seen_at': t1 - 5}) is None
          and routes._after_auth(w.store, 'claude', {'seen_at': t1 + 5}) is not None, auth)
    back = accounts.manual_switch(w.store, '1', at=t1 + 200)
    check('and back to A: its freshest sign-in (refA2) is in Claude Code again, B\'s kept in its slot',
          back['switched'] and w.item()['claudeAiOauth']['refreshToken'] == 'refA2'
          and (w.slot(B) or {}).get('refreshToken') == 'refB1', back)
    try:
        accounts.switch(w.store, C)
        check('an account Orbit does not hold is refused', False)
    except accounts.AccountError:
        check('an account Orbit does not hold is refused', True)


# ---------------------------------------------------------------- ⑧ ⑨ choosing, reading

def choosing():
    print('⑧ which account is chosen')

    def row(uuid, five, week, week_in, **more):
        return dict({'uuid': uuid, 'priority': 100, 'usage': {
            'five_hour': {'pct': five, 'resets_at': NOW + 3600}, 'seven_day': {'pct': week, 'resets_at': NOW + week_in},
            'at': NOW}}, **more)

    def chosen(rows):
        found = accounts.pick({'accounts': {r['uuid']: r for r in rows}}, A, 0.98, NOW)
        return found and found['uuid']
    live = row(A, 99, 40, 86400)
    check('the weekly window that resets first', chosen([live, row(B, 10, 30, 2 * 86400), row(C, 10, 30, 86400)]) == C)
    check('a lower priority number first', chosen([live, row(B, 10, 30, 2 * 86400, priority=5), row(C, 10, 30, 86400)])
          == B)
    for name, extra in (('off', {'disabled': True}), ('with a reading error', {'probe_error': 'x'}),
                        ('at its limit until later', {'exhausted_until': NOW + 600})):
        check('not one ' + name, chosen([live, row(B, 10, 30, 2 * 86400), row(C, 10, 30, 86400, **extra)]) == B)
    check('not one at the threshold of its 5-hour window', chosen([live, row(B, 10, 30, 2 * 86400),
                                                                   row(C, 98.5, 30, 86400)]) == B)
    reset = row(C, 99, 30, 86400)
    reset['usage']['five_hour']['resets_at'] = NOW - 60
    check('…unless that window has reset since it was read', chosen([live, row(B, 10, 30, 2 * 86400), reset]) == C)
    check('not one whose usage was never read', chosen([live, {'uuid': B, 'priority': 1}]) is None)
    check('nobody with room: none', chosen([live, row(B, 99, 30, 86400)]) is None)


def reading(base):
    print('⑨ usage: who renews which token')
    w = World(base, 'reading')
    w.sign_in(oauth(A, 'tokA1', 'refA1', expires_in=-60), profile(A))      # Claude Code's own token just expired
    accounts.add_current(w.store)
    w.hold(B, oauth(B, 'tokB1', 'refB1', expires_in=-60))
    w.api.renewals['refB1'] = (200, {'access_token': 'tokB2', 'refresh_token': 'refB2', 'expires_in': 28800,
                                     'scope': 'user:inference user:profile'})
    w.api.usage['tokB2'] = usage_body(5.0, 20.0)
    data = w.data()
    read = accounts.probe(w.store, data, at=NOW, force=True)
    accounts.save(w.store, data)
    check('the account in use is not renewed by Orbit (Claude Code renews its own): no reading, said why',
          A not in read and 'renewed by Claude Code' in (data['accounts'][A].get('probe_error') or '')
          and not any(c[2] == 'refA1' for c in w.api.renewed()), data['accounts'][A].get('probe_error'))
    check('an idle account\'s expired token is renewed, saved in its slot first, then used',
          B in read and (w.slot(B) or {}).get('refreshToken') == 'refB2' and (w.slot(B) or {}).get('accessToken') == 'tokB2'
          and data['accounts'][B]['usage']['seven_day']['pct'] == 20.0, w.slot(B))
    calls = len(w.api.calls)
    accounts.probe(w.store, data, at=NOW + 30)
    check('read again only when due (not 30 s later)', len(w.api.calls) == calls, w.api.calls[calls:])
    w.hold(C, oauth(C, 'tokC1', 'refC1', expires_in=-60))
    data = w.data()
    accounts.probe(w.store, data, [C], at=NOW, force=True)
    check('a refused renewal is shown on that account (sign in again)',
          'sign in again' in (data['accounts'][C].get('probe_error') or ''), data['accounts'][C].get('probe_error'))


# ---------------------------------------------------------------- ⑩ ⑪ by itself, at the limit

def two_accounts(base, name, a_five=99.0, b_five=10.0):
    w = World(base, name)
    w.api.usage['tokA1'] = usage_body(a_five, 40.0)
    accounts.add_current(w.store)
    w.hold(B, oauth(B, 'tokB1', 'refB1'))
    w.api.usage['tokB1'] = usage_body(b_five, 30.0)
    return w


def by_itself(base):
    print('⑩ by itself: the round switches before the account runs out')
    w = two_accounts(base, 'auto')
    moved = accounts.patrol(w.store, at=NOW)
    check('A at 99% of its 5-hour window, B with room: switched to B (threshold)', (moved or {}).get('switched')
          and moved['to'] == B and moved['why'] == 'threshold' and w.item()['claudeAiOauth']['accountUuid'] == B, moved)
    w.api.usage['tokB1'] = usage_body(99.5, 30.0)
    w.api.usage['tokA1'] = usage_body(10.0, 30.0)
    again = accounts.rotate(w.store, 'threshold', at=NOW + 60)
    check('not twice within the gap (%d s), though B is now at the threshold too' % accounts.SWITCH_GAP,
          again.get('switched') is False and 'less than' in again['why']
          and w.item()['claudeAiOauth']['accountUuid'] == B, again)
    check('…later it switches back', (accounts.patrol(w.store, at=NOW + 400) or {}).get('to') == A)

    w = two_accounts(base, 'auto-off')
    accounts.settings(w.store, auto=False)
    check('automatic switching off: nothing', accounts.patrol(w.store, at=NOW) is None
          and w.item()['claudeAiOauth']['accountUuid'] == A)
    w = two_accounts(base, 'one')
    accounts.change(w.store, EMAIL[B], disabled=True)
    check('one account on: nothing', accounts.patrol(w.store, at=NOW) is None)
    w = two_accounts(base, 'unheld')
    w.sign_in(oauth(D, 'tokD1', 'refD1'), profile(D))
    check('signed in to an account Orbit does not hold: left alone', accounts.patrol(w.store, at=NOW) is None
          and w.item()['claudeAiOauth']['accountUuid'] == D)
    w = two_accounts(base, 'full', b_five=99.0)
    moved = accounts.patrol(w.store, at=NOW)
    check('no account with room: not switched, said why', (moved or {}).get('switched') is False
          and 'no other account has room' in moved['why'] and w.item()['claudeAiOauth']['accountUuid'] == A, moved)
    w = two_accounts(base, 'calm', a_five=50.0)
    check('below the threshold: nothing', accounts.patrol(w.store, at=NOW) is None)

    w = two_accounts(base, 'limit', a_five=40.0)
    check('a per-minute rate limit: not switched', accounts.on_limit(w.store, {'kind': 'per-minute', 'resets_at': NOW
                                                                               + 60}) is None)
    check('a refusal for payment: not switched', accounts.on_limit(w.store, {'kind': 'credits', 'paid': True}) is None)
    moved = accounts.on_limit(w.store, {'kind': '5-hour', 'resets_at': NOW + 7200})
    check('stopped at its 5-hour limit: switched to B at once, A marked at its limit until the reset',
          (moved or {}).get('to') == B and w.data()['accounts'][A].get('exhausted_until') == NOW + 7200, moved)


def limit_line(at, resets):
    return {'type': 'assistant', 'uuid': 'limit-%d' % at, 'timestamp': iso(at), 'isApiErrorMessage': True,
            'error': 'rate_limit', 'apiError': 'usage_limit_reached', 'apiErrorStatus': 429,
            'quotaLimits': {'status': 'rejected', 'resetsAt': resets},
            'message': {'model': '<synthetic>', 'role': 'assistant', 'content': [
                {'type': 'text', 'text': "You've hit your 5-hour limit · resets 2:50pm (Asia/Seoul)"}]}}


def write(path, records, mode='w'):
    with open(path, mode, encoding='utf-8') as handle:
        for record in records:
            handle.write(json.dumps(record) + '\n')


def make_repo(base, name):
    root = base / name
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    (root / 'app.py').write_text('print("hello")\n')
    subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', '-C', str(root), 'add', '.'], check=True)
    subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', '-C', str(root), 'commit', '-q', '-m', 'f'], check=True)
    return root


def session(base, store, sid):
    root = make_repo(base, 'repo-' + sid)
    attach.set_switch(store, 'on', root)
    transcript = base / 'transcripts' / (sid + '.jsonl')
    transcript.parent.mkdir(parents=True, exist_ok=True)
    write(transcript, [{'type': 'user', 'message': {'role': 'user', 'content': 'hi'}}])
    pay = {'cwd': str(root), 'session_id': sid, 'transcript_path': str(transcript)}
    attach.handle(store, 'session-start', dict(pay, source='startup'), 'claude')
    attach.handle(store, 'prompt', dict(pay, prompt='Build the export screens and their tests'), 'claude')
    return pay


def context(reply):
    return ((reply or {}).get('hookSpecificOutput') or {}).get('additionalContext') or ''


def at_the_limit(base):
    print('⑪ at the limit, through the prompt hook')
    w = two_accounts(base, 'flow', a_five=40.0)
    w.api.usage.pop('tokB1')
    w.api.usage['tokB1'] = usage_body(10.0, 30.0)
    s1 = session(w.base, w.store, 'S1')
    s3 = session(w.base, w.store, 'S3')                     # another session, open across the switch
    write(s1['transcript_path'], [limit_line(NOW - 60, NOW + 7200)], mode='a')
    reply = attach.handle(w.store, 'prompt', dict(s1, prompt='continue the export'), 'claude')
    reason = (reply or {}).get('reason') or ''
    check('the prompt of a session stopped at its limit: Orbit switches to B and says so (the prompt not sent)',
          (reply or {}).get('decision') == 'block' and 'stopped at its 5-hour limit' in reason
          and 'now signed in to b@team.example' in reason and 'send the same words again' in reason, reply)
    check('Claude Code is signed in to B', w.item()['claudeAiOauth']['accountUuid'] == B)
    went = attach.handle(w.store, 'prompt', dict(s1, prompt='continue the export'), 'claude')
    check('the same words again go on (the limit belongs to the account left)', not (went or {}).get('decision'), went)
    check('…and that session hears the change once, with its subagents and teammates',
          "sign-in changed" in context(went) and 'a@team.example → b@team.example' in context(went)
          and 'subagents and teammates' in context(went), context(went))
    third = attach.handle(w.store, 'prompt', dict(s1, prompt='and the tests'), 'claude')
    check('…once: the next prompt does not repeat it', 'sign-in changed' not in context(third), context(third))
    other = attach.handle(w.store, 'prompt', dict(s3, prompt='go on'), 'claude')
    check('another session open across the switch hears it at its next prompt', 'sign-in changed' in context(other),
          context(other))
    s2 = session(w.base, w.store, 'S2')                     # started after the switch
    later = attach.handle(w.store, 'prompt', dict(s2, prompt='next step'), 'claude')
    check('a session started after the switch is told nothing (it was on B from its start)',
          'sign-in changed' not in context(later), context(later))


def round_after_switch(base):
    print('⑫ the round continues a session stopped at its limit once every session has the new sign-in')
    w = two_accounts(base, 'round', a_five=40.0)
    supervision.configure(w.store, 'auto')
    root = make_repo(w.base, 'patrol')
    attach.set_switch(w.store, 'on', root)

    def stopped(sid):
        task = attach.create(w.store, root, 'Make the export robust for empty input', 'claude', sid,
                             done=['D1 the export handles every list, including an empty one'])
        wake.note(w.store, sid, 'claude', 'stop', TMUX)
        transcript = w.base / (sid + '.jsonl')
        write(transcript, [limit_line(time.time() - 30, time.time() + 7200)])
        w.store.preference(verifier.TRANSCRIPT_KEY + sid, str(transcript))
        return task['id']

    class Pane:
        def __init__(self):
            self.sent = []

        def __call__(self, argv):
            self.sent.append(argv)
            return (0, EMPTY) if argv[1] in ('capture-pane', 'read-screen') else (0, '')

    def outcome(results, tid):
        return [o for t, _, o in results if t == tid]
    with patch.object(wake, 'allowed', return_value=(True, 0)):
        control = stopped('S-WAIT')
        out = outcome(patrol.sweep(w.store, Pane(), at=time.time() + patrol.IDLE_BEFORE + 30, desktop=False), control)
        check('control: no switch — after the idle wait it is left at its limit', out == ['limited'], out)
        tid = stopped('S-GO')
        switched_at = time.time() + 2
        accounts.manual_switch(w.store, EMAIL[B], at=switched_at)
        accounts.settings(w.store, auto=False)               # this part is about the continuation, not the round's switch
        pane = Pane()
        out = outcome(patrol.sweep(w.store, pane, at=switched_at + 20, desktop=False), tid)
        check('20 s after the switch: not yet (sessions read the sign-in within 30 s)', out == ['recent'], out)
        out = outcome(patrol.sweep(w.store, pane, at=switched_at + 40, desktop=False), tid)
        check('40 s after: continued now, not after the 5-minute idle wait',
              out == ['continued'] and any(a[1] in ('send-keys', 'send-panel') for a in pane.sent), (out, pane.sent[-3:]))


# ---------------------------------------------------------------- ⑬ teamclaude

def teamclaude(base):
    print('⑬ teamclaude\'s accounts are taken over')
    w = World(base, 'teamclaude')
    config = w.base / 'teamclaude.json'
    rows = [{'type': 'oauth', 'name': EMAIL[A], 'accountUuid': A, 'orgUuid': ORG, 'accessToken': 'tokA-tc',
             'refreshToken': 'refA-tc', 'expiresAt': int((NOW + 600) * 1000), 'organizationType': 'claude_team'},
            {'type': 'oauth', 'name': EMAIL[C], 'accountUuid': C, 'orgUuid': ORG, 'orgName': 'Team Org',
             'accessToken': 'tokC1', 'refreshToken': 'refC1', 'expiresAt': int((NOW + 600) * 1000),
             'organizationType': 'claude_team', 'priority': 3},
            {'type': 'oauth', 'name': EMAIL[D], 'accountUuid': D, 'refreshToken': 'refD1', 'disabled': True},
            {'type': 'apikey', 'name': 'console', 'apiKey': 'sk-ant-x'}]
    config.write_text(json.dumps({'accounts': rows}))
    taken = accounts.add_teamclaude(w.store, config)
    data = w.data()
    check('the OAuth accounts are held (A, C, D); the API key row is not', sorted(e['uuid'] for e in taken) == [A, C, D]
          and len(data['accounts']) == 3, [e['uuid'] for e in taken])
    check('the account in use is taken from Claude Code\'s own item, not the proxy\'s older copy',
          (w.slot(A) or {}).get('refreshToken') == 'refA1', w.slot(A))
    check('the others from the proxy: slot, email, priority, off', (w.slot(C) or {}).get('refreshToken') == 'refC1'
          and data['accounts'][C]['email'] == EMAIL[C] and data['accounts'][C]['priority'] == 3
          and data['accounts'][D]['disabled'] is True, data['accounts'][C])
    check('no API key and no token in accounts.json', 'sk-ant-x' not in (Path(w.store.home) / accounts.FILE).read_text()
          and 'refC1' not in (Path(w.store.home) / accounts.FILE).read_text())


# ---------------------------------------------------------------- ⑭ every tool refused

def refused_line(at, sidechain=False, text=REFUSAL):
    return {'type': 'user', 'timestamp': iso(at), 'isSidechain': sidechain, 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': 'toolu_%d' % at, 'is_error': True, 'content': text}]}}


def tools_refused(base):
    print('⑭ a session whose every tool is refused')
    if blocked is None:
        check('harness/blocked.py exists', False, MISSING_BLOCKED)
    else:
        path = base / 'blocked.jsonl'
        write(path, [refused_line(NOW - 300, text='ok: 3 files'), refused_line(NOW - 200), refused_line(NOW - 100),
                     refused_line(NOW - 50)])
        found = blocked.tools_blocked(str(path))
        check('three refusals in a row since the last tool that ran', (found or {}).get('count') == 3
              and found['since'] == iso(NOW - 200), found)
        write(path, [refused_line(NOW - 40, text='done')], mode='a')
        check('a tool that ran since ends it', blocked.tools_blocked(str(path)) is None)
        write(path, [refused_line(NOW - 30, text="The user doesn't want to proceed with this tool use.")], mode='a')
        check('a refusal of one call (a permission denied) is not a blocked session', blocked.tools_blocked(str(path)) is None)
        write(path, [refused_line(NOW - 20, sidechain=True)], mode='a')
        check('a subagent\'s refusal is not the session\'s', blocked.tools_blocked(str(path)) is None)

    store = Store(base / 'home-blocked')
    pay = session(base, store, 'S-BLOCKED')
    write(pay['transcript_path'], [refused_line(NOW - 200), refused_line(NOW - 100)], mode='a')
    stop = attach.handle(store, 'stop', dict(pay, stop_hook_active=False), 'claude')
    message = (stop or {}).get('systemMessage') or ''
    check('the Stop does not send it back; it says why and the way out',
          (stop or {}).get('decision') != 'block' and 'can no longer run any tool' in message
          and '코드모드 꺼줘' in message and 'route run claude --carry' in message, stop)
    check('…once per spell: the next Stop says nothing',
          attach.handle(store, 'stop', dict(pay, stop_hook_active=False), 'claude') is None)
    binding = store.session_task('S-BLOCKED')
    kinds = [e['kind'] for e in store.events(binding['task_id'])] if binding else []
    check('the task records tools_blocked', 'tools_blocked' in kinds, kinds[-5:])
    write(pay['transcript_path'], [refused_line(NOW - 60, text='ran'), refused_line(NOW - 30)], mode='a')
    again = attach.handle(store, 'stop', dict(pay, stop_hook_active=False), 'claude')
    check('a new spell after a tool ran is told again', 'can no longer run any tool' in ((again or {}).get('systemMessage')
                                                                                          or ''), again)
    store.close()


# ---------------------------------------------------------------- ⑮ the command line

def run_cli(home, *argv):
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['--home', str(home)] + list(argv))
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 2
        err.write(str(stop.code))
    return code, out.getvalue(), err.getvalue()


def command_line(base):
    print('⑮ the command line')
    if accounts is None:
        code, out, err = run_cli(base / 'home-cli', 'account', 'list')
        check('cosmos-orbit account list runs', code == 0, (code, err[-200:]))
        return
    w = two_accounts(base, 'cli', a_five=27.0)
    home = w.store.home
    code, out, _ = run_cli(home, 'account')
    check('account (list): both accounts, A in use, the bars', code == 0 and '> 1 a@team.example' in out
          and '  2 b@team.example' in out and '27%' in out, out)
    code, out, _ = run_cli(home, 'account', 'status', '2')
    check('account status 2: only B', code == 0 and 'b@team.example' in out and '> 1 a@team.example' not in out, out)
    code, out, _ = run_cli(home, 'account', 'switch', '1')
    check('account switch 1 (the one in use): not switched, said why', code == 0 and 'not switched' in out
          and 'already signed in' in out, out)
    code, out, _ = run_cli(home, 'account', 'priority', '2', '5')
    check('account priority 2 5', code == 0 and json.loads(out)['priority'] == 5, out)
    code, out, _ = run_cli(home, 'account', 'off', 'b@team.example')
    check('account off EMAIL', code == 0 and json.loads(out)['disabled'] is True, out)
    code, out, _ = run_cli(home, 'account', 'on', 'b')
    check('account on NAME (the part before @)', code == 0 and json.loads(out)['disabled'] is False, out)
    code, out, _ = run_cli(home, 'account', 'auto', 'off')
    check('account auto off', code == 0 and json.loads(out)['auto'] is False, out)
    code, out, _ = run_cli(home, 'account', 'threshold', '95')
    check('account threshold 95', code == 0 and json.loads(out)['threshold'] == 0.95, out)
    code, _, err = run_cli(home, 'account', 'threshold', '20')
    check('a threshold below 50% is refused', code == 2 and 'between 50 and 100' in err, err)
    code, out, _ = run_cli(home, 'account', 'list', '--json')
    check('account list --json: the accounts, no token', code == 0 and len(json.loads(out)['accounts']) == 2
          and not any(s in out for s in ('tokA1', 'refA1', 'tokB1', 'refB1')), out[:200])
    code, _, err = run_cli(home, 'account', 'add')
    check('account add without a terminal: refused with how to run it', code == 2 and '! cosmos-orbit account add' in err,
          err)
    code, _, err = run_cli(home, 'account', 'switch', 'nobody')
    check('an unknown account: exit 2 with the reason', code == 2 and 'no account matches' in err, err)
    code, out, _ = run_cli(home, 'account', 'remove', 'b@team.example')
    check('account remove EMAIL: B gone with its slot', code == 0 and json.loads(out)['removed'] == EMAIL[B]
          and w.slot(B) is None and B not in w.data()['accounts'], out)
    code, out, _ = run_cli(home, 'commands')
    check('the commands list has the account commands', 'cosmos-orbit account add' in out and 'account switch N' in out,
          out[-300:])


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-accounts-'))
    try:
        if accounts is None:
            check('harness/accounts.py exists', False, MISSING_ACCOUNTS)
        else:
            with guarded():
                keychain_wrapper()
                import_status(base)
                add_and_switch(base)
                choosing()
                reading(base)
                by_itself(base)
                at_the_limit(base)
                round_after_switch(base)
                teamclaude(base)
        tools_refused(base)
        command_line(base)
    finally:
        os.environ.pop('CLAUDE_CONFIG_DIR', None)
        shutil.rmtree(base, ignore_errors=True)
    print('\n%s — %d failed' % ('FAIL' if FAILED else 'all checks passed', len(FAILED)))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
