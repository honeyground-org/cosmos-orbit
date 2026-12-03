"""Sessions switched by name: "루미 위젯으로 옮겨 줘" moves the screen and the keyboard to that session.

The user, 2026-12-03: "우리가 각 세션이 cmux 터미널로 띄워저 있잖아? 거기서 만약 보이스로 컨트롤을 한다고 하면 각 세션을
옮겨가도록 할 수 있어?", then "스위칭 기능과 응답을 읽어 주는 것을 개발을 해야해." A prompt that only asks to move (a name
the screen shows and a moving word, nothing else) is not sent to the model: Orbit selects that cmux workspace and
focuses the pane, so the next words, typed or dictated (Claude Code's /voice, the Mac's dictation), go to that
session. The move is said aloud too when answers are read aloud (voice.py), so it works without looking.

What can be named, as cmux shows it (the sidebar on the left, the panes of a workspace on the right):
  - a workspace by its name in the sidebar ("루미 위젯으로 가 줘"), or its place from the top ("3번으로");
  - a pane by its tab title ("AEO 프롬프트 최적화로 옮겨");
  - "옆 칸" / "다른 칸": the next terminal pane of this workspace; "다음" / "이전": the workspace below or above.
A name matches when it is a title or a part of one; when no title holds it, by its words, for names a dictation
spells otherwise ("에어리스 통합" for "Aeris 통합": "통합" meets one title only). A name that matches nothing lets the
prompt on unchanged, so "이 함수를 utils로 옮겨 줘" still reaches the model; when several places match equally, they
are named back and nothing moves. "cosmos-orbit go NAME" does the same from a shell or a Shortcut; "cosmos-orbit go"
lists what can be named.
"""
import json
import os
import re
import shutil
import subprocess

HANGUL = re.compile(r'[가-힣]')
MAX_PROMPT = 40                     # a move is a short line; a longer prompt is work for the model
VERBS = r'(?:옮겨|옮기|이동|전환|넘어가|가|바꿔|돌아가)'
TAIL = r'(?:\s*(?:해|하자|해요|해라|줘|주세요|줄래|줄래요|자|요|봐|라|볼까))*'
KO_MOVE = re.compile(r'^(?P<target>.+?)\s*(?:으로|로|에)\s*(?:좀\s*)?' + VERBS + TAIL + r'$')
EN_MOVE = re.compile(r'^(?:please\s+)?(?:switch|go|move|jump)\s+(?:back\s+)?to\s+(?P<target>.+?)(?:\s+please)?$', re.I)
SUFFIX = re.compile(r'\s*(?:세션|작업\s*공간|탭|화면|쪽|session|workspace|tab|pane)$', re.I)
NUMBER = re.compile(r'^(\d{1,2})\s*(?:번(?:째)?|th|st|nd|rd)?$', re.I)
NEXT_PANE = re.compile(r'^(?:옆|다른|반대편?|오른쪽|왼쪽)\s*칸$|^(?:next|other)\s+pane$', re.I)
NEXT = re.compile(r'^(?:다음|아래)$|^next$', re.I)
PREVIOUS = re.compile(r'^(?:이전|위|앞)$|^(?:previous|prev)$', re.I)
SPLIT = re.compile(r'[\s·|/\-_:.,()\[\]]+')


def cli(environ=None):
    env = os.environ if environ is None else environ
    path = env.get('CMUX_BUNDLED_CLI_PATH') or shutil.which('cmux', path=env.get('PATH'))
    return path if path and os.access(path, os.X_OK) else None


def _run(argv, environ, timeout=5):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              env=dict(environ, CMUX_QUIET='1'))
    except (OSError, subprocess.SubprocessError):
        return None, ''
    return done.returncode, done.stdout


def title_of(text):
    """A tab title without the folder Claude Code adds after ' | '."""
    text = ' '.join(str(text or '').split())
    return text.split(' | ')[0].strip() if ' | ' in text else text


def layout(environ=None, run=None):
    """What cmux shows, or None outside cmux:
    {'cli', 'active': {'surface', 'workspace', 'window'} (the keyboard's pane), 'caller': the same for this session's
    own pane (CMUX_SURFACE_ID) or None, 'workspaces': [{'id', 'title', 'window', 'number' (1.. down the sidebar of
    its window), 'terminals': [{'id', 'title', 'pane'}]}]}, the current window first."""
    env = os.environ if environ is None else environ
    path = cli(env)
    if not path:
        return None
    code, out = (run or _run)([path, '--json', '--id-format', 'both', 'tree', '--all'], env)
    if code != 0:
        return None
    try:
        tree = json.loads(out)
    except ValueError:
        return None
    workspaces = []
    for window in sorted(tree.get('windows') or [], key=lambda w: (not w.get('current'), w.get('index') or 0)):
        ordered = sorted(window.get('workspaces') or [], key=lambda w: w.get('index') or 0)
        for number, workspace in enumerate(ordered, 1):
            terminals = [{'id': surface['id'], 'title': title_of(surface.get('title')), 'pane': pane.get('id')}
                         for pane in workspace.get('panes') or [] for surface in pane.get('surfaces') or []
                         if surface.get('type') == 'terminal' and surface.get('id')]
            workspaces.append({'id': workspace.get('id'), 'title': ' '.join(str(workspace.get('title') or '').split()),
                               'window': window.get('id'), 'number': number, 'terminals': terminals})

    def point(found):
        found = found or {}
        return ({'surface': found.get('surface_id'), 'workspace': found.get('workspace_id'),
                 'window': found.get('window_id')} if found.get('surface_id') else None)

    result = {'cli': path, 'active': point(tree.get('active')), 'caller': None, 'workspaces': workspaces}
    mine = env.get('CMUX_SURFACE_ID') or env.get('CMUX_PANEL_ID')
    if mine:
        workspace, terminal = place(result, mine)
        if terminal:
            result['caller'] = {'surface': terminal['id'], 'workspace': workspace['id'], 'window': workspace['window']}
    return result


def place(view, surface):
    """(workspace, terminal) that holds this surface id, or (None, None)."""
    for workspace in (view or {}).get('workspaces') or []:
        for terminal in workspace['terminals']:
            if surface and terminal['id'].upper() == str(surface).upper():
                return workspace, terminal
    return None, None


def asked(text):
    """The place a short prompt asks to move to (its words, as said), or None when it asks for anything else."""
    text = ' '.join(str(text or '').split()).strip().rstrip('.!?。')
    if not text or len(text) > MAX_PROMPT:
        return None
    found = KO_MOVE.match(text) or EN_MOVE.match(text)
    if not found:
        return None
    target = found.group('target').strip()
    if not NEXT_PANE.match(target):
        target = SUFFIX.sub('', target).strip()
    return target or None


def _norm(text):
    return SPLIT.sub('', str(text or '').lower())


def _words(text):
    return [word for word in SPLIT.split(str(text or '').lower()) if word]


def _score(target, title):
    said, shown = _norm(target), _norm(title)
    if not said or not shown:
        return 0
    if said == shown:
        return 3
    if len(said) >= 2 and said in shown:
        return 2
    words, titled = _words(target), _words(title)
    met = [word for word in words if len(word) >= 2 and any(word == other or word in other for other in titled)]
    return 1 if met and len(met) * 2 >= len(words) else 0


def _here(view):
    """The pane a relative move starts from: this session's own, else the keyboard's."""
    point = view.get('caller') or view.get('active') or {}
    return place(view, point.get('surface'))


def resolve(view, target):
    """{'workspace', 'terminal' (None: the workspace as it is), 'label'} for the place named, or {'error': why,
    'candidates': [labels]} when it is out of range or several match, or None when nothing matches."""
    workspaces = view['workspaces']
    here_ws, here_t = _here(view)
    window = (here_ws or {}).get('window') or (workspaces[0]['window'] if workspaces else None)
    same_window = [w for w in workspaces if w['window'] == window]
    number = NUMBER.match(target)
    if number:
        wanted = int(number.group(1))
        for workspace in same_window:
            if workspace['number'] == wanted:
                return {'workspace': workspace, 'terminal': None, 'label': workspace['title'] or '%d번' % wanted}
        return {'error': 'range', 'number': wanted, 'count': len(same_window), 'candidates': []}
    if NEXT_PANE.match(target):
        if not here_ws or len(here_ws['terminals']) < 2:
            return {'error': 'no-pane', 'candidates': []}
        index = next((i for i, t in enumerate(here_ws['terminals']) if t['id'] == here_t['id']), 0)
        terminal = here_ws['terminals'][(index + 1) % len(here_ws['terminals'])]
        return {'workspace': here_ws, 'terminal': terminal, 'label': terminal['title'] or '옆 칸'}
    step = 1 if NEXT.match(target) else -1 if PREVIOUS.match(target) else 0
    if step:
        if not here_ws or len(same_window) < 2:
            return {'error': 'no-workspace', 'candidates': []}
        index = next(i for i, w in enumerate(same_window) if w['id'] == here_ws['id'])
        workspace = same_window[(index + step) % len(same_window)]
        return {'workspace': workspace, 'terminal': None, 'label': workspace['title']}
    scored = []
    for workspace in workspaces:
        scored.append((_score(target, workspace['title']), workspace, None))
        for terminal in workspace['terminals']:
            alone = len(workspace['terminals']) == 1
            scored.append((_score(target, terminal['title']), workspace, None if alone else terminal))
    best = max([s[0] for s in scored] or [0])
    if not best:
        return None
    places = {}
    for score, workspace, terminal in scored:
        if score == best:
            places[(workspace['id'], terminal['id'] if terminal else None)] = (workspace, terminal)
    whole = [key for key in places if key[1] is None]
    if len(places) > 1 and len(whole) == 1 and all(key[0] == whole[0][0] for key in places):
        places = {whole[0]: places[whole[0]]}          # a workspace and panes inside it: the workspace
    if len(places) > 1:
        return {'error': 'ambiguous', 'candidates': [label(w, t) for w, t in places.values()]}
    workspace, terminal = next(iter(places.values()))
    return {'workspace': workspace, 'terminal': terminal, 'label': label(workspace, terminal)}


def label(workspace, terminal=None):
    if terminal and terminal['title'] and terminal['title'] != workspace['title']:
        return '%s · %s' % (workspace['title'], terminal['title']) if workspace['title'] else terminal['title']
    return workspace['title'] or (terminal or {}).get('title') or '?'


def move(view, place_, environ=None, run=None):
    """Select the workspace (its window first when it is another) and focus the pane. Returns (ok, why)."""
    env = os.environ if environ is None else environ
    run = run or _run
    workspace, terminal = place_['workspace'], place_.get('terminal')
    steps = []
    active = view.get('active') or {}
    if workspace['window'] and active.get('window') and workspace['window'] != active['window']:
        steps.append(['focus-window', '--window', workspace['window']])
    steps.append(['select-workspace', '--workspace', workspace['id']])
    if terminal:
        steps.append(['focus-panel', '--panel', terminal['id'], '--workspace', workspace['id']])
    for step in steps:
        code, _ = run([view['cli']] + step, env)
        if code != 0:
            return False, 'cmux %s: exit %s' % (step[0], code)
    return True, None


def _ro(word):
    """으로 or 로 after a word, as Korean says it."""
    last = str(word or '').rstrip()[-1:]
    if last and '가' <= last <= '힣':
        final = (ord(last) - 0xAC00) % 28
        return '로' if final in (0, 8) else '으로'
    return '로'


def spoken(text):
    """A title as it is said: no separators read out."""
    return ' '.join(re.sub(r'\s*[·|/]+\s*', ', ', str(text or '')).split())


def go(target, environ=None, run=None, korean=True):
    """Move to the place named. {'moved': bool, 'said': screen words, 'speak': words to say aloud or None,
    'place': label} or None when there is no cmux or nothing is named so (the prompt goes on)."""
    env = os.environ if environ is None else environ
    view = layout(env, run)
    if not view or not view['workspaces']:
        return None
    found = resolve(view, target)
    if not found:
        return None
    error = found.get('error')
    if error == 'ambiguous':
        names = ' · '.join("'%s'" % c for c in found['candidates'][:6])
        return {'moved': False, 'said': ("'%s'에 맞는 곳이 여럿입니다: %s. 이름을 조금 더 말해 주세요. 아무 데도 옮기지 "
                                         "않았습니다." % (target, names)) if korean else
                ("Several places match '%s': %s. Say a little more of the name; nothing moved." % (target, names)),
                'speak': ('%s에 맞는 곳이 여럿이에요. 이름을 조금 더 말해 주세요.' % spoken(target)) if korean else
                ('Several places match %s. Say a little more of the name.' % spoken(target)), 'place': None,
                'candidates': found['candidates']}
    if error:
        why = {'range': ('%d번 작업 공간은 없습니다. 지금 %d개입니다.' % (found.get('number', 0), found.get('count', 0)),
                         'There is no workspace %d; there are %d.' % (found.get('number', 0), found.get('count', 0))),
               'no-pane': ('이 작업 공간에는 다른 칸이 없습니다.', 'This workspace has no other pane.'),
               'no-workspace': ('옮겨 갈 다른 작업 공간이 없습니다.', 'There is no other workspace.')}[error]
        return {'moved': False, 'said': why[0] if korean else why[1], 'speak': why[0] if korean else why[1],
                'place': None}
    place_ = found
    active = (view.get('active') or {}).get('surface')
    target_surface = place_['terminal']['id'] if place_.get('terminal') else None
    here_ws, _ = place(view, active)
    name = place_['label']
    if (target_surface and active and target_surface.upper() == active.upper()) or \
            (not target_surface and here_ws and here_ws['id'] == place_['workspace']['id']):
        return {'moved': False, 'said': ("이미 '%s'에 있습니다." % name) if korean else ("Already at '%s'." % name),
                'speak': ('이미 %s에 있어요.' % spoken(name)) if korean else ('Already at %s.' % spoken(name)),
                'place': name, 'here': True}
    ok, why = move(view, place_, env, run)
    if not ok:
        return {'moved': False, 'said': ("'%s'%s 옮기지 못했습니다 (%s)." % (name, _ro(name), why)) if korean else
                ("Could not move to '%s' (%s)." % (name, why)), 'speak': None, 'place': name}
    return {'moved': True, 'place': name,
            'said': ("'%s'%s 옮겼습니다. 이어서 말하거나 치면 그 세션에 들어갑니다. 이 말은 모델에 보내지 않았습니다."
                     % (name, _ro(name))) if korean else
            ("Moved to '%s'. What you say or type next goes to that session; this line was not sent to the model."
             % name),
            'speak': ('%s%s 옮겼어요.' % (spoken(name), _ro(name))) if korean else ('Moved to %s.' % spoken(name))}


def on_prompt(store, payload, host, environ=None, run=None, speak=None):
    """The prompt hook's part: a block reply when the prompt only asks to move and a place is named so, else None."""
    text = str(payload.get('prompt') or '')
    target = asked(text)
    if not target:
        return None
    korean = bool(HANGUL.search(text))
    result = go(target, environ, run, korean)
    if not result:
        return None
    if result.get('speak') and speak:
        speak(result['speak'])
    return {'decision': 'block', 'reason': 'Orbit: ' + result['said']}


def listing(environ=None, run=None):
    """What can be named: each workspace with its number and its panes, the keyboard's place marked."""
    view = layout(environ, run)
    if not view:
        return None
    active = (view.get('active') or {}).get('surface')
    rows = []
    for workspace in view['workspaces']:
        rows.append({'number': workspace['number'], 'workspace': workspace['title'],
                     'panes': [t['title'] for t in workspace['terminals']],
                     'here': any(active and t['id'].upper() == active.upper() for t in workspace['terminals'])})
    return rows
