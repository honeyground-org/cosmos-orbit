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
Nobody says an id. The user, 2026-12-03: "우리는 아이디를 알수는 없어. 그래서 어떤 작업 세션으로 이동해라고만 해도
알수가 있어야해. 그래서 잘 모르면 다시 질문을 하고. 맞으면 이동을 하고 맞는지 확인이 필요하면 여기 어떤 어떤 작업을 하는
세션이 맞나요? 라는 식으로 확답을 하도록". So a session is also named by what it works on: its Orbit task's goal and the
user's last request in it (restore.py reads both), beside its tab title. Three answers, by how sure the name is:
  - sure (a title, or a part of one, names one place): moved, and said so;
  - likely (one place, by some of its words or its work only): moved, then asked "여기는 '…' 작업을 하는 세션이에요.
    맞나요?" — "맞아" keeps it, "아니야" moves on to the next likely place (back to where you were when none is left);
  - unsure (several alike, or a session asked for that nothing names): nothing moves, the places are read out
    numbered with their work ("1번 루미 위젯, 위젯 디자인 …"), and "2번" or a name answers.
The question waits three minutes for its answer, in the pane that will hear it; anything else said there goes on to
that session as usual. A prompt without the word 세션 (or 작업 공간, 칸, 탭, "…하던/하는") moves only by a title, so
"이 함수를 utils로 옮겨 줘" still reaches the model. "cosmos-orbit go NAME" does the same from a shell or a Shortcut;
"cosmos-orbit go" lists what can be named, with each pane's work.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

HANGUL = re.compile(r'[가-힣]')
MAX_PROMPT = 40                     # a move is a short line; a longer prompt is work for the model
VERBS = r'(?:옮겨|옮기|이동|전환|넘어가|가|바꿔|돌아가)'
TAIL = (r'(?:\s*(?:해|하자|해요|해라|해봐|줘|줘요|줘봐|주라|주세요|주실래요|주시겠어요|주시겠어|줄래|줄래요|줄래요|'
        r'줄수\s*있어|줄\s*수\s*있어요?|자|요|봐|봐요|라|볼까|볼까요))*')
KO_MOVE = re.compile(r'^(?P<target>.+?)\s*(?:으로|로|에)\s*(?:좀\s*)?' + VERBS + TAIL + r'$')
EN_MOVE = re.compile(r'^(?:please\s+)?(?:switch|go|move|jump)\s+(?:back\s+)?to\s+(?P<target>.+?)(?:\s+please)?$', re.I)
SUFFIX = re.compile(r'\s*(?:세션|작업\s*공간|탭|화면|쪽|session|workspace|tab|pane)$', re.I)
NUMBER = re.compile(r'^(\d{1,2})\s*(?:번(?:째)?|th|st|nd|rd)?$', re.I)
NEXT_PANE = re.compile(r'^(?:옆|다른|반대편?|오른쪽|왼쪽)\s*칸$|^(?:next|other)\s+pane$', re.I)
NEXT = re.compile(r'^(?:다음|아래)$|^next$', re.I)
PREVIOUS = re.compile(r'^(?:이전|위|앞)$|^(?:previous|prev)$', re.I)
SPLIT = re.compile(r'[\s·|/\-_:.,()\[\]]+')
# What a dictation writes around the words (Claude Code's /voice and the Mac's dictation through an earphone's
# microphone, the user 2026-12-03: "음성의 경우 명령을 블루투스 이어폰을 사용하는 경우도 잘 동작이 되어야 해."): commas,
# periods and question marks, a filler or the assistant's name first ("음, …", "올빗, …"), numbers in words ("삼 번",
# "세 번째").
PUNCT = re.compile(r'[,，、!?！？。…~"“”‘’]+|(?<![0-9A-Za-z])\.|\.(?![0-9A-Za-z])')
FILLER = re.compile(r'^(?:(?:음+|으음|어+|아+|자|그럼|그러면|저기요?|있잖아|이제|일단|오케이|okay|ok|hey|헤이)\s+'
                    r'|(?:올빗아?|orbit)\s+)+', re.I)
SINO = {'일': 1, '이': 2, '삼': 3, '사': 4, '오': 5, '육': 6, '륙': 6, '칠': 7, '팔': 8, '구': 9}
NATIVE = {'첫': 1, '한': 1, '하나': 1, '두': 2, '둘': 2, '세': 3, '셋': 3, '네': 4, '넷': 4, '다섯': 5, '여섯': 6,
          '일곱': 7, '여덟': 8, '아홉': 9, '열': 10}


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


ACCESS_FILE = 'cmux-access.json'     # under <home>/voice: each pane's pass to the cmux socket (0600)
ACCESS_KEEP = 24
ACCESS_REFRESH = 600                 # a pane's pass already kept is written again only after this many seconds


def _access_path(home):
    return Path(home) / 'voice' / ACCESS_FILE


def _access_read(home):
    try:
        data = json.loads(_access_path(home).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and v.get('capability')} if isinstance(data, dict) else {}


def _access_write(home, data):
    path = _access_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    keep = dict(sorted(data.items(), key=lambda kv: -(kv[1].get('at') or 0))[:ACCESS_KEEP])
    temp = path.with_name(path.name + '.%d.tmp' % os.getpid())
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as out:
        json.dump(keep, out)
    os.replace(str(temp), str(path))


def remember_access(home, environ=None, now=None):
    """In a cmux pane (Orbit's hooks run there): keep the pass cmux gave this pane (CMUX_SOCKET_CAPABILITY), so that
    Orbit's own listening, a login item outside cmux, can still reach cmux. cmux takes a process by that pass, not by
    who started it (a login item without it is refused, "cmux 내부에서 시작된 프로세스만"; with it, served), so no cmux
    setting is changed. One entry a pane, newest kept, in a 0600 file under the 0700 Orbit home. True when written."""
    env = os.environ if environ is None else environ
    capability, surface = env.get('CMUX_SOCKET_CAPABILITY'), env.get('CMUX_SURFACE_ID') or env.get('CMUX_PANEL_ID')
    if not capability or not surface:
        return False
    now = time.time() if now is None else now
    data = _access_read(home)
    old = data.get(surface) or {}
    if old.get('capability') == capability and now - (old.get('at') or 0) < ACCESS_REFRESH:
        return False
    data[surface] = {'capability': capability, 'socket': env.get('CMUX_SOCKET_PATH') or '',
                     'cli': env.get('CMUX_BUNDLED_CLI_PATH') or '', 'at': now}
    _access_write(home, data)
    return True


def lend_access(home, environ=None, run=None):
    """Outside cmux (no pass of its own): the newest pass a pane left that cmux still takes, set in environ (os.environ
    by default, so every cmux call this process makes carries it). A pass cmux refuses (its pane closed, cmux
    restarted) is dropped. Returns the pane whose pass is lent, or None (inside a pane, or none taken)."""
    env = os.environ if environ is None else environ
    if env.get('CMUX_SOCKET_CAPABILITY'):
        return None
    data = _access_read(home)
    dropped = []
    lent = None
    for surface, entry in sorted(data.items(), key=lambda kv: -(kv[1].get('at') or 0)):
        trial = dict(env, CMUX_SOCKET_CAPABILITY=entry['capability'])
        if entry.get('socket'):
            trial['CMUX_SOCKET_PATH'] = entry['socket']
        if entry.get('cli') and not trial.get('CMUX_BUNDLED_CLI_PATH'):
            trial['CMUX_BUNDLED_CLI_PATH'] = entry['cli']
        path = cli(trial)
        if not path:
            break
        code, _ = (run or _run)([path, '--json', 'tree'], trial)
        if code == 0:
            for key in ('CMUX_SOCKET_CAPABILITY', 'CMUX_SOCKET_PATH', 'CMUX_BUNDLED_CLI_PATH'):
                if trial.get(key):
                    env[key] = trial[key]
            lent = surface
            break
        dropped.append(surface)
    if dropped:
        for surface in dropped:
            data.pop(surface, None)
        _access_write(home, data)
    return lent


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
            terminals = [{'id': surface['id'], 'title': title_of(surface.get('title')), 'pane': pane.get('id'),
                          'tty': surface.get('tty'),
                          'focused': bool(pane.get('focused') and surface.get('selected_in_pane', True))}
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


EXPLICIT = re.compile(r'세션|작업\s*공간|칸|탭|하던|하는|했던|session|workspace|pane|tab', re.I)


def plain(text):
    """A prompt as typed or dictated, made plain: the punctuation a dictation adds gone, spaces collapsed."""
    return ' '.join(PUNCT.sub(' ', str(text or '')).split())


def _unfilled(target):
    """A target without the filler or the name said before it ("음, 루미 위젯" → "루미 위젯"), unless nothing is
    left of it then ("올빗 세션" stays)."""
    bare = FILLER.sub('', target).strip()
    return bare if bare and SUFFIX.sub('', bare).strip() else target


def number_of(text, bare=False):
    """The number a place is called by, typed or dictated: "3번", "3", "삼 번", "세 번째", "셋째", "2번이요"
    (bare: "둘", "셋" alone too, as an answer to a numbered list); None for anything else."""
    said = re.sub(r'\s+', '', plain(text)).lower()
    said = re.sub(r'(?:이요|요|거|것|세션)+$', '', said)
    found = re.fullmatch(r'(\d{1,2})(?:번째|번|째|th|st|nd|rd)?', said)
    if found:
        return int(found.group(1))
    found = re.fullmatch(r'([일이삼사오육륙칠팔구십]{1,3})(?:번째|번)', said)
    if found:
        digits = found.group(1)
        tens, _, ones = digits.partition('십') if '십' in digits else ('', '', digits)
        if '십' in digits:
            value = (SINO.get(tens, 0) if tens else 1) * 10 + (SINO.get(ones, 0) if ones else 0)
            return value if (not tens or tens in SINO) and (not ones or ones in SINO) else None
        return SINO.get(digits)
    found = re.fullmatch(r'(첫|한|하나|두|둘|세|셋|네|넷|다섯|여섯|일곱|여덟|아홉|열)(번째|째|번)?', said)
    if found and (found.group(2) or bare):
        return NATIVE[found.group(1)]
    return None


def asked(text):
    """{'target': the place a short prompt asks to move to, as said; 'explicit': it says it is a session (세션, 칸,
    "…하던"), so its work may name it and an unknown name is asked back}, or None for anything else."""
    text = plain(text)
    if not text or len(FILLER.sub('', text)) > MAX_PROMPT:
        return None
    found = KO_MOVE.match(text) or EN_MOVE.match(text) or EN_MOVE.match(FILLER.sub('', text).strip())
    if not found:
        return None
    target = _unfilled(found.group('target').strip())
    explicit = bool(EXPLICIT.search(target))
    if not NEXT_PANE.match(target):
        target = SUFFIX.sub('', target).strip()
    return {'target': target, 'explicit': explicit} if target else None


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


STOP = {'하던', '하는', '했던', '하고', '있는', '작업', '세션', '그', '거', '것', '데', '쪽', '곳', '중인', '중', '일',
        'the', 'session', 'one', 'that', 'working', 'on'}
ENDING = re.compile(r'(?:하던거|하던|하는|했던|하고|중인|에서|으로|을|를|이|가|은|는|의|로|에)$')


def _terms(target):
    """The words of a name worth looking for in a session's work: no particles, no "하던", no "세션"."""
    out = []
    for word in _words(target):
        if word in STOP:
            continue
        if len(word) > 2:
            word = ENDING.sub('', word)
        if word and word not in STOP and (len(word) >= 2 or not HANGUL.search(word)):
            out.append(word)
    return out


def _coverage(target, *texts):
    terms = _terms(target)
    corpus = _norm(' '.join(t for t in texts if t))
    if not terms or not corpus:
        return 0.0
    return sum(1 for term in terms if _norm(term) in corpus) / len(terms)


def _units(view):
    """Every place a name can lead to: a workspace as it is, and each pane of a workspace with several."""
    units = []
    for workspace in view['workspaces']:
        if not workspace['terminals']:
            continue
        alone = len(workspace['terminals']) == 1
        units.append((workspace, None))
        if not alone:
            units.extend((workspace, terminal) for terminal in workspace['terminals'])
    return units


def _work_of(workspace, terminal):
    if terminal is None and len(workspace['terminals']) == 1:
        terminal = workspace['terminals'][0]
    return (terminal or {}).get('work') or ''


def _about_of(workspace, terminal):
    if terminal is None and len(workspace['terminals']) == 1:
        terminal = workspace['terminals'][0]
    return (terminal or {}).get('about') or ''


def _title_of(workspace, terminal):
    if terminal is None and len(workspace['terminals']) == 1:
        return workspace['terminals'][0]['title']
    return (terminal or {}).get('title') or ''


def candidate(workspace, terminal):
    return {'workspace': workspace['id'], 'terminal': terminal['id'] if terminal else None,
            'label': label(workspace, terminal), 'work': _work_of(workspace, terminal)}


def resolve(view, target, explicit=False):
    """{'tier': 'sure' | 'likely', 'workspace', 'terminal' (None: the workspace as it is), 'label', 'candidates'},
    {'tier': 'unsure', 'candidates'}, {'error': why} for a number past the end and the like, or None when nothing
    is named so (the prompt goes on). Titles name a place; a session's work does only when the prompt says it asks
    for a session (explicit)."""
    workspaces = view['workspaces']
    here_ws, here_t = _here(view)
    window = (here_ws or {}).get('window') or (workspaces[0]['window'] if workspaces else None)
    same_window = [w for w in workspaces if w['window'] == window]
    wanted = number_of(target)
    if wanted:
        for workspace in same_window:
            if workspace['number'] == wanted:
                return dict(candidate(workspace, None), tier='sure', workspace=workspace, terminal=None,
                            label=workspace['title'] or '%d번' % wanted)
        return {'error': 'range', 'number': wanted, 'count': len(same_window)}
    if NEXT_PANE.match(target):
        if not here_ws or len(here_ws['terminals']) < 2:
            return {'error': 'no-pane'}
        index = next((i for i, t in enumerate(here_ws['terminals']) if t['id'] == here_t['id']), 0)
        terminal = here_ws['terminals'][(index + 1) % len(here_ws['terminals'])]
        return dict(candidate(here_ws, terminal), tier='sure', workspace=here_ws, terminal=terminal,
                    label=terminal['title'] or '옆 칸')
    step = 1 if NEXT.match(target) else -1 if PREVIOUS.match(target) else 0
    if step:
        if not here_ws or len(same_window) < 2:
            return {'error': 'no-workspace'}
        index = next(i for i, w in enumerate(same_window) if w['id'] == here_ws['id'])
        workspace = same_window[(index + step) % len(same_window)]
        return dict(candidate(workspace, None), tier='sure', workspace=workspace, terminal=None,
                    label=workspace['title'])
    scored = []
    for workspace, terminal in _units(view):
        title = max(_score(target, workspace['title']) if terminal is None else 0,
                    _score(target, _title_of(workspace, terminal)))
        work = _coverage(target, _title_of(workspace, terminal), _work_of(workspace, terminal),
                         _about_of(workspace, terminal), workspace['title'])
        scored.append((title, work, workspace, terminal))
    best_title = max([s[0] for s in scored] or [0])
    if best_title >= 2:
        top = [s for s in scored if s[0] == best_title]
        whole = [s for s in top if s[3] is None]
        if len(top) > 1 and len(whole) == 1 and all(s[2]['id'] == whole[0][2]['id'] for s in top):
            top = whole                                  # a workspace and panes inside it: the workspace
        if len(top) == 1:
            _, _, workspace, terminal = top[0]
            return dict(candidate(workspace, terminal), tier='sure', workspace=workspace, terminal=terminal,
                        candidates=[candidate(workspace, terminal)])
        return {'tier': 'unsure', 'candidates': [candidate(s[2], s[3]) for s in top][:6]}
    if not explicit and not best_title:
        return None                                      # not said to be a session, and no title holds its words
    held = [s for s in scored if s[1] > 0]               # the words it holds, titles and work alike
    whole = {s[2]['id']: s[1] for s in held if s[3] is None}
    held = [s for s in held if (s[3] is not None and s[1] > whole.get(s[2]['id'], 0)) or   # a pane: more than its
            (s[3] is None and not any(o[2]['id'] == s[2]['id'] and o[3] is not None and o[1] > s[1] for o in held))]
    ranked = sorted(held, key=lambda s: -s[1])           # workspace says; the workspace: when no pane of it says more
    if not ranked:
        return None
    first = ranked[0][1]
    second = ranked[1][1] if len(ranked) > 1 else 0
    if first >= 0.5 and first - second >= 0.25:
        _, _, workspace, terminal = ranked[0]
        return dict(candidate(workspace, terminal), tier='likely', workspace=workspace, terminal=terminal,
                    candidates=[candidate(s[2], s[3]) for s in ranked[:3]])
    return {'tier': 'unsure', 'candidates': [candidate(s[2], s[3]) for s in ranked[:4]]}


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


def _session_work(store, session, host):
    """(what the session works on, in one line; the words to look for it by). From its Orbit task: the latest request
    it was given in that session (a question to it is not its work), with the task's goal and its last requests to
    search; without a task, the user's last request in its transcript (restore.py)."""
    from . import restore
    from .attach import NO_TASK
    row = store.session_task(session)
    if row and row['task_id'] and row['task_id'] != NO_TASK:
        try:
            task = store.get(row['task_id'])
        except ValueError:
            task = None
        if task:
            data = task.get('data') or {}
            data = json.loads(data) if isinstance(data, str) else data
            prompts = [p for p in data.get('prompts') or [] if isinstance(p, dict)
                       and p.get('session') in (None, session)]
            work = [p.get('text') for p in prompts if p.get('kind') != 'question'
                    and len(restore._plain(p.get('text'), 200)) >= 8]
            goal = data.get('goal') or task.get('prompt')
            shown = restore._plain(work[-1] if work else goal, 60)
            about = ' '.join(restore._plain(t, 200) for t in [goal] + [p.get('text') for p in prompts[-6:]] if t)
            if shown:
                return shown, about
    path = restore.transcript(store, session, host)
    last = restore._plain(restore.last_request(path, host), 60) if path else ''
    return last, last


def describe(store, view):
    """Each pane's work: what the newest session in it works on (_session_work)."""
    if store is None or not view:
        return view
    for workspace in view['workspaces']:
        for terminal in workspace['terminals']:
            terminal.setdefault('work', '')
            terminal.setdefault('about', '')
            try:
                row = store.db.execute('SELECT session, host FROM terminals WHERE lower(target)=lower(?) '
                                       'ORDER BY at DESC LIMIT 1', (terminal['id'],)).fetchone()
                if row:
                    terminal['work'], terminal['about'] = _session_work(store, row[0], row[1])
            except Exception:  # noqa: BLE001 - a pane without its work is still a pane
                continue
    return view


PENDING = 'go_pending:'
PENDING_SECONDS = 180
YES = re.compile(r'^(?:응+|어|네+|넵|예|맞아|맞아요|맞습니다|맞네|맞네요|맞음|그래|그래요|좋아|좋아요|ㅇㅇ|여기|여기야|'
                 r'여기예요|여기에요|여기요|오케이|yes|yep|yeah|right|correct|ok|okay)'
                 r'(?:\s*(?:응|네|예|맞아|맞아요|맞습니다|맞네요|맞음|여기|여기야|여기예요|여기에요|여기요|거기|이거야|'
                 r'그거야|그거예요|요))*$', re.I)
NO = re.compile(r'^(?:아니|아니야|아니요|아뇨|아닌데|틀려|틀렸어|no|nope|wrong)(?:\s*(?:야|요|에요))?', re.I)
CANCEL = re.compile(r'^(?:취소|됐어|그만|안\s*가도\s*돼|cancel|never\s*mind)', re.I)
ORDINAL = {'첫': 1, '한': 1, '하나': 1, '두': 2, '둘': 2, '세': 3, '셋': 3, '네': 4, '넷': 4, '다섯': 5, '여섯': 6}
PICK = re.compile(r'^(?:(?P<digits>\d{1,2})\s*(?:번째|번|째)?|(?P<word>첫|한|두|세|네|다섯|여섯)\s*(?:번째|번|째)'
                  r'|(?P<bare>하나|둘|셋|넷|다섯|여섯))(?:\s*(?:거|것|세션))?(?:\s*(?:으로|로))?'
                  r'(?:\s*(?:가|가\s*줘|옮겨|옮겨\s*줘|이동|해|줘|요))*$')


def remember(store, surface, state):
    if store is not None and surface:
        store.preference(PENDING + surface.upper(), json.dumps(dict(state, at=time.time()), ensure_ascii=False))


def pending(store, surface, now=None):
    """The question waiting for its answer in this pane, or None (none, or older than three minutes)."""
    if store is None or not surface:
        return None
    raw = store.preference(PENDING + surface.upper())
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except ValueError:
        return None
    return state if (now or time.time()) - float(state.get('at') or 0) <= PENDING_SECONDS else None


def forget(store, surface):
    if store is not None and surface:
        store.preference(PENDING + surface.upper(), '')


def _find(view, chosen):
    """(workspace, terminal) in a fresh view for a remembered candidate, or (None, None) when it is gone."""
    for workspace in view['workspaces']:
        if workspace['id'] == chosen.get('workspace'):
            if not chosen.get('terminal'):
                return workspace, None
            for terminal in workspace['terminals']:
                if terminal['id'] == chosen['terminal']:
                    return workspace, terminal
    return None, None


def _work_words(chosen, korean=True):
    work = _short(chosen.get('work'), 50)
    if not work:
        return ''
    return (" — '%s'" % work) if korean else (" — '%s'" % work)


def _short(text, limit):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _menu(candidates, korean=True):
    rows = []
    for number, chosen in enumerate(candidates, 1):
        rows.append(('%d번 %s%s' % (number, chosen['label'], _work_words(chosen))) if korean else
                    ('%d) %s%s' % (number, chosen['label'], _work_words(chosen, False))))
    return ', '.join(rows)


def _ask_which(store, origin, candidates, korean, lead):
    remember(store, origin, {'kind': 'choose', 'candidates': candidates})
    menu = _menu(candidates, korean)
    if korean:
        said = '%s %s 중 어느 세션인가요? 번호나 이름으로 말해 주세요. 아직 옮기지 않았습니다.' % (lead, menu)
        speak = '%s %s. 어느 세션인가요?' % (lead, spoken(menu))
    else:
        said = '%s %s. Which session? Say its number or name; nothing moved yet.' % (lead, menu)
        speak = '%s %s. Which session?' % (lead, spoken(menu))
    return {'moved': False, 'said': said, 'speak': speak, 'place': None, 'candidates': candidates, 'asked': 'choose'}


def _arrive(store, view, chosen, environ, run, korean, origin=None, rest=None, confirm=False):
    """Move to a candidate; when confirm, ask in the pane it lands in whether it is the one."""
    workspace, terminal = _find(view, chosen)
    if not workspace:
        return {'moved': False, 'said': ("'%s'이(가) 지금 cmux에 없습니다." % chosen['label']) if korean else
                ("'%s' is not in cmux any more." % chosen['label']), 'speak': None, 'place': None}
    name = chosen['label']
    active = (view.get('active') or {}).get('surface')
    here_ws, _ = place(view, active)
    if (terminal and active and terminal['id'].upper() == active.upper()) or \
            (not terminal and here_ws and here_ws['id'] == workspace['id']):
        return {'moved': False, 'said': ("이미 '%s'에 있습니다." % name) if korean else ("Already at '%s'." % name),
                'speak': ('이미 %s에 있어요.' % spoken(name)) if korean else ('Already at %s.' % spoken(name)),
                'place': name, 'here': True}
    ok, why = move(view, {'workspace': workspace, 'terminal': terminal}, environ, run)
    if not ok:
        return {'moved': False, 'said': ("'%s'%s 옮기지 못했습니다 (%s)." % (name, _ro(name), why)) if korean else
                ("Could not move to '%s' (%s)." % (name, why)), 'speak': None, 'place': name}
    if not confirm:
        return {'moved': True, 'place': name,
                'said': ("'%s'%s 옮겼습니다. 이어서 말하거나 치면 그 세션에 들어갑니다. 이 말은 모델에 보내지 "
                         "않았습니다." % (name, _ro(name))) if korean else
                ("Moved to '%s'. What you say or type next goes to that session; this line was not sent to the "
                 "model." % name),
                'speak': ('%s%s 옮겼어요.' % (spoken(name), _ro(name))) if korean else ('Moved to %s.' % spoken(name))}
    if terminal:
        landed = terminal['id']
    else:                                                 # the workspace as it is: the pane it keeps the keyboard in
        focused = [t for t in workspace['terminals'] if t.get('focused')] or workspace['terminals'][:1]
        landed = focused[0]['id'] if focused else None
    remember(store, landed, {'kind': 'confirm', 'chosen': chosen, 'rest': rest or [], 'origin': origin})
    work = _short(chosen.get('work'), 50) or name
    if korean:
        question = "여기는 '%s' 작업을 하는 세션이에요. 맞나요?" % work
        said = ("'%s'%s 옮겼습니다. %s 맞으면 '맞아', 아니면 '아니야'라고 말해 주세요." % (name, _ro(name), question))
        speak = '%s%s 옮겼어요. %s' % (spoken(name), _ro(name), spoken(question))
    else:
        question = "This is the session working on '%s'. Is it the one?" % work
        said = "Moved to '%s'. %s Say yes, or no." % (name, question)
        speak = 'Moved to %s. %s' % (spoken(name), spoken(question))
    return {'moved': True, 'place': name, 'said': said, 'speak': speak, 'asked': 'confirm'}


def go(store, target, environ=None, run=None, korean=True, explicit=False, origin=None):
    """Move to the place named, ask which one, or ask to confirm. {'moved', 'said': screen words, 'speak': words to
    say aloud or None, 'place', 'asked': 'choose' | 'confirm' | None} or None when there is no cmux or nothing is
    named so (the prompt goes on)."""
    env = os.environ if environ is None else environ
    view = describe(store, layout(env, run))
    if not view or not view['workspaces']:
        return None
    origin = origin or (view.get('caller') or view.get('active') or {}).get('surface')
    found = resolve(view, target, explicit)
    if found is None:
        if not explicit:
            return None
        everything = [candidate(w, t) for w, t in _units(view) if t is None or len(w['terminals']) > 1][:6]
        return _ask_which(store, origin, everything, korean, ("'%s' 세션을 찾지 못했어요. 지금 열린 곳은" % target)
                          if korean else ("No session is named '%s'. Open now:" % target))
    error = found.get('error')
    if error:
        why = {'range': ('%d번 작업 공간은 없습니다. 지금 %d개입니다.' % (found.get('number', 0), found.get('count', 0)),
                         'There is no workspace %d; there are %d.' % (found.get('number', 0), found.get('count', 0))),
               'no-pane': ('이 작업 공간에는 다른 칸이 없습니다.', 'This workspace has no other pane.'),
               'no-workspace': ('옮겨 갈 다른 작업 공간이 없습니다.', 'There is no other workspace.')}[error]
        return {'moved': False, 'said': why[0] if korean else why[1], 'speak': why[0] if korean else why[1],
                'place': None}
    if found['tier'] == 'unsure':
        return _ask_which(store, origin, found['candidates'], korean,
                          ("'%s'에 맞는 곳이 여럿이에요." % target) if korean else ("Several places match '%s':" % target))
    chosen = candidate(found['workspace'], found['terminal'])
    chosen['label'] = found.get('label') or chosen['label']
    rest = [c for c in found.get('candidates') or [] if (c['workspace'], c['terminal']) !=
            (chosen['workspace'], chosen['terminal'])]
    return _arrive(store, view, chosen, env, run, korean, origin, rest, confirm=found['tier'] == 'likely')


def answer(store, state, text, surface, environ=None, run=None, korean=True):
    """The answer to a question Orbit asked in this pane: a result like go()'s, or None to let the prompt on."""
    words = plain(text)                                  # "네, 맞아요." as a dictation writes it is "네 맞아요"
    forget(store, surface)                                # one answer per question; asking again remembers again
    if not words or len(words) > MAX_PROMPT:
        return None
    if CANCEL.match(words):
        return {'moved': False, 'said': '알겠어요. 더 옮기지 않습니다.' if korean else 'All right; nothing more moves.',
                'speak': '알겠어요.' if korean else 'All right.', 'place': None}
    env = os.environ if environ is None else environ
    if state.get('kind') == 'confirm':
        if YES.match(words):
            return {'moved': False, 'said': '좋아요. 여기서 이어서 말하면 됩니다.' if korean else 'Good; go on here.',
                    'speak': '좋아요.' if korean else 'Good.', 'place': state['chosen']['label'], 'here': True}
        found = NO.match(words)
        if not found:
            return None                                   # work for this session
        again = asked(words[found.end():].strip(' ,'))
        if again:
            return go(store, again['target'], env, run, korean, again['explicit'], state.get('origin'))
        view = describe(store, layout(env, run))
        if not view:
            return None
        rest = state.get('rest') or []
        if rest:
            return _arrive(store, view, rest[0], env, run, korean, state.get('origin'), rest[1:], confirm=True)
        back = place(view, state.get('origin'))
        if back[0]:
            move(view, {'workspace': back[0], 'terminal': back[1]}, env, run)
        everything = [candidate(w, t) for w, t in _units(view) if t is None or len(w['terminals']) > 1][:6]
        return _ask_which(store, state.get('origin'), everything, korean,
                          '다른 후보가 없어서 원래 칸으로 돌아왔어요. 지금 열린 곳은' if korean else
                          'No other match; back where you were. Open now:')
    if state.get('kind') == 'choose':
        candidates = state.get('candidates') or []
        again = asked(words)
        number = number_of(again['target'] if again else words, bare=True)
        if not number:
            picked = PICK.match(words)
            number = (int(picked.group('digits')) if picked.group('digits') else
                      ORDINAL.get(picked.group('word') or picked.group('bare'), 0)) if picked else 0
        if number:
            if 1 <= number <= len(candidates):
                view = describe(store, layout(env, run))
                return _arrive(store, view, candidates[number - 1], env, run, korean) if view else None
            remember(store, surface, state)
            return {'moved': False, 'said': ('%d번은 없어요. 1번부터 %d번 중에 말해 주세요.' % (number, len(candidates)))
                    if korean else ('There is no %d; say 1 to %d.' % (number, len(candidates))),
                    'speak': ('%d번은 없어요.' % number) if korean else ('There is no %d.' % number), 'place': None}
        name = again['target'] if again else words
        scored = sorted(((_score(name, c['label']) + _coverage(name, c['label'], c.get('work')), c)
                         for c in candidates), key=lambda s: -s[0])
        if scored and scored[0][0] >= 0.5 and (len(scored) < 2 or scored[0][0] - scored[1][0] >= 0.25):
            view = describe(store, layout(env, run))
            return _arrive(store, view, scored[0][1], env, run, korean) if view else None
        if again:
            return go(store, again['target'], env, run, korean, again['explicit'], surface)
        if YES.match(words) or NO.match(words):
            return _ask_which(store, surface, candidates, korean, '번호나 이름으로 골라 주세요.' if korean else
                              'Pick one by its number or name:')
    return None


def on_prompt(store, payload, host, environ=None, run=None, speak=None):
    """The prompt hook's part: the answer to a question Orbit asked in this pane, or a move asked for; a block reply
    with what happened, or None to let the prompt on."""
    env = os.environ if environ is None else environ
    text = str(payload.get('prompt') or '')
    korean = bool(HANGUL.search(text))
    surface = env.get('CMUX_SURFACE_ID') or env.get('CMUX_PANEL_ID')
    result = None
    state = pending(store, surface)
    if state:
        result = answer(store, state, text, surface, env, run, korean)
    if result is None:
        want = asked(text)
        if not want:
            return None
        result = go(store, want['target'], env, run, korean, want['explicit'], surface)
    if not result:
        return None
    if result.get('speak') and speak:
        speak(result['speak'])
    return {'decision': 'block', 'reason': 'Orbit: ' + result['said']}


def listing(environ=None, run=None, store=None):
    """What can be named: each workspace with its number and its panes (and their work), the keyboard's place marked."""
    view = describe(store, layout(environ, run))
    if not view:
        return None
    active = (view.get('active') or {}).get('surface')
    rows = []
    for workspace in view['workspaces']:
        rows.append({'number': workspace['number'], 'workspace': workspace['title'],
                     'panes': [{'title': t['title'], 'work': t.get('work') or ''} for t in workspace['terminals']],
                     'here': any(active and t['id'].upper() == active.upper() for t in workspace['terminals'])})
    return rows
