"""Codex's voice conversation switched by saying so: talk, pause (the microphone muted), or off.

The user, 2026-12-03: "codex의 경우 기본이 chatgpt의 라이브 모드의 리슨을 하고 있는 거 같아. 말하기 모드/멈춤 모드등 모드
전환을 할 수 있도록 해." Codex 0.172 has a voice conversation (a realtime model hears you and hands Codex the text):
"/voice" starts or stops it, "/voice mute" mutes or unmutes its microphone, "/voice stop" ends it (read from its
code: "Usage: /voice [settings|mute|stop]", "Start or stop a voice conversation.", "Mute or unmute the voice
microphone."). Two of the three toggle, so the pane's screen is read first and a command is typed only when it moves
the conversation the way asked:

    talk  ("코덱스 말하기 모드", "코덱스 음성 켜", "코덱스 마이크 켜")  off: /voice   muted: /voice mute   listening: nothing
    pause ("코덱스 멈춰", "코덱스 멈춤 모드", "코덱스 음소거")        listening: /voice mute   muted or off: nothing
    off   ("코덱스 음성 꺼", "코덱스 보이스 끝내")                   listening or muted: /voice stop   off: nothing

Measured on Codex 0.172 in cmux (2026-12-03): "/voice mute" with no conversation answers "Start voice mode before
muting the microphone." and "/voice stop" with none does nothing, so a wrong reading of an idle pane harms nothing.

Which Codex: the one named before "코덱스" (a workspace or pane title, "루미 위젯 코덱스 멈춰"); else the Codex pane the
prompt came from (said to Codex itself); else the one Codex pane in a voice conversation; else the pane the keyboard is
in when it runs Codex; else the only Codex pane. Several and none of these: nothing is typed and Orbit asks which, by
name. A Codex pane is one whose newest Orbit session is a Codex one, or whose screen shows Codex's banner.

Typed by the detached typist (typist.py) after the hook returns, never with --force: a pane where you were writing
something refuses the keys and keeps your text. Typed into the Codex pane the prompt came from, the blocked prompt the
host put back is emptied first. Outside cmux nothing is typed.
"""
import json
import os
from pathlib import Path
import re
import time

from . import go, typist

VERBS = (('talk', r'말하기(?:\s*모드)?|말할게|말할래|듣기(?:\s*모드)?|다시\s*들어|들어|음소거\s*해제|unmute|talk|listen|시작|start'),
         ('pause', r'멈춤(?:\s*모드)?|멈춰|멈추기|일시\s*정지|잠깐|음소거|조용히|mute|pause'),
         ('off_or_mute', r'꺼라|꺼|끄기|끄|off'),
         ('on', r'켜라|켜기|켜|on'),
         ('off', r'끝내|끝|종료|stop|end'))
CODEX = re.compile(
    r'^\s*(?:음+[,.]?\s*)?(?:(?P<name>[^\s,.][^,.]{0,24}?)\s*(?:의|에서|에|세션|칸)?\s+)?(?:코덱스|codex)\s*(?:의\s*)?[,.]?\s*'
    r'(?P<noun>음성|보이스|voice|마이크|mic|목소리)?\s*(?:(?:모드|mode)\s*)?(?:를|을|은|는)?\s*'
    r'(?P<verb>' + '|'.join('(?:%s)' % pattern for _, pattern in VERBS) + r')\s*'
    r'(?:(?:모드|mode)\s*)?(?:으로|로)?\s*(?:(?:바꿔|전환해|해|돌려|줄래)\s*)?(?:줘요|줘|주세요|요)?\s*[.!?。]*\s*$', re.I)
COMMAND = {('talk', 'off'): '/voice', ('talk', 'muted'): '/voice mute',
           ('pause', 'listening'): '/voice mute',
           ('off', 'listening'): '/voice stop', ('off', 'muted'): '/voice stop'}
SAID = {('talk', 'off'): '코덱스 음성 대화를 켤게요. 말하면 들어요.',
        ('talk', 'muted'): '코덱스 마이크를 다시 켤게요. 말하기 모드예요.',
        ('talk', 'listening'): '코덱스는 이미 듣고 있어요.',
        ('pause', 'listening'): '코덱스 마이크를 끌게요. 멈춤 모드예요. 다시 말하려면 코덱스 말하기 모드, 라고 하세요.',
        ('pause', 'muted'): '코덱스는 이미 멈춤 모드예요.',
        ('pause', 'off'): '코덱스 음성 대화가 꺼져 있어요.',
        ('off', 'listening'): '코덱스 음성 대화를 끌게요.', ('off', 'muted'): '코덱스 음성 대화를 끌게요.',
        ('off', 'off'): '코덱스 음성 대화는 이미 꺼져 있어요.'}
BANNER = re.compile(r'OpenAI Codex|>_ Codex', re.I)
MUTED = re.compile(r'\bmuted\b|\bunmute\b|마이크\s*꺼짐', re.I)
LISTENING = re.compile(r'\blistening\b|\bheard\b|\bconnecting\b|\bspeaking\b|/voice stop', re.I)
FOOTER_LINES = 8


def asked(text):
    """{'want': 'talk'|'pause'|'off', 'name': the Codex named or None} for a prompt that only asks that of Codex's
    voice ("코덱스 멈춰", "루미 위젯 코덱스 말하기 모드로", "codex mute"), else None: work goes on ("코덱스 설정 파일 고쳐 줘")."""
    match = CODEX.match(str(text or ''))
    if not match:
        return None
    verb = match.group('verb').lower()
    want = next(kind for kind, pattern in VERBS if re.fullmatch(pattern, verb, re.I))
    microphone = (match.group('noun') or '').lower() in ('마이크', 'mic')
    if want == 'off_or_mute':
        want = 'pause' if microphone else 'off'
    elif want == 'on':
        want = 'talk'
    name = (match.group('name') or '').strip() or None
    if name and len(name.split()) > 3:
        return None                                     # a sentence that ends in "코덱스 멈춰", not a name
    return {'want': want, 'name': name}


def state_of(screen):
    """'listening', 'muted' or 'off' from the bottom of a Codex pane: its status line says listening, heard,
    connecting or muted while a conversation runs (Codex 0.172's strings); the conversation's own text above it is
    not read, so a word in an answer cannot switch anything."""
    lines = [line for line in str(screen or '').splitlines() if line.strip()][-FOOTER_LINES:]
    bottom = '\n'.join(lines)
    if MUTED.search(bottom):
        return 'muted'
    if LISTENING.search(bottom):
        return 'listening'
    return 'off'


def _codex_panes(store, view, reader):
    found = []
    for workspace in (view or {}).get('workspaces') or []:
        for terminal in workspace['terminals']:
            host = None
            if store is not None:
                try:
                    row = store.db.execute('SELECT host FROM terminals WHERE lower(target)=lower(?) ORDER BY at DESC '
                                           'LIMIT 1', (terminal['id'],)).fetchone()
                    host = row[0] if row else None
                except Exception:  # noqa: BLE001 - the screen still tells
                    host = None
            screen = reader(terminal['id'])
            if host == 'codex' or (host is None and BANNER.search(screen or '')):
                found.append({'workspace': workspace, 'terminal': terminal, 'screen': screen,
                              'state': state_of(screen)})
    return found


def _label(pane):
    return go.label(pane['workspace'], pane['terminal'])


def choose(store, view, name, caller_is_codex, reader):
    """(the pane, None) or (None, why): see the module's text for the order."""
    panes = _codex_panes(store, view, reader)
    if not panes:
        return None, 'none'
    if name:
        wanted = go._norm(name)
        named = [p for p in panes if wanted and (wanted in go._norm(p['workspace']['title'])
                                                 or wanted in go._norm(p['terminal']['title']))]
        return (named[0], None) if len(named) == 1 else (None, 'name')
    caller = (view.get('caller') or {}).get('surface')
    if caller_is_codex and caller:
        mine = [p for p in panes if p['terminal']['id'].upper() == caller.upper()]
        if mine:
            return mine[0], None
    voiced = [p for p in panes if p['state'] != 'off']
    if len(voiced) == 1:
        return voiced[0], None
    active = (view.get('active') or {}).get('surface')
    here = [p for p in panes if active and p['terminal']['id'].upper() == active.upper()]
    if here:
        return here[0], None
    if len(panes) == 1:
        return panes[0], None
    return None, 'several'


def on_prompt(store, payload, host, environ=None, run=None, speak=None, spawn=None):
    """The prompt hook's part: a prompt that only asks Codex's voice to talk, pause or stop is answered by Orbit
    (blocked) and the command typed into that Codex; None for any other prompt."""
    want = asked(payload.get('prompt'))
    if not want:
        return None
    view = go.layout(environ, run)
    if not view:
        return {'decision': 'block', 'reason': "Orbit: Codex's voice is switched by typing into its pane, and that "
                                               'needs cmux; nothing was typed.'}
    terminal = {'cli': view['cli'], 'kind': 'cmux'}

    def reader(surface):
        if run is not None:
            code, out = run([view['cli'], 'read-screen', '--surface', surface, '--lines', '40'], environ)
            return out if code == 0 else ''
        return typist.read_pane(dict(terminal, target=surface), surface)

    pane, why = choose(store, view, want['name'], host == 'codex', reader)
    if not pane:
        names = [_label(p) for p in _codex_panes(store, view, reader)]
        line = {'none': '열린 코덱스가 없어요.',
                'name': '%s라는 코덱스를 못 찾았어요.' % want['name'] if want['name'] else ''}.get(why) or (
            '어느 코덱스인가요? %s. 이름을 붙여서 다시 말해 주세요.' % ', '.join(names))
        if speak:
            speak(line)
        return {'decision': 'block', 'reason': 'Orbit: nothing typed into Codex: %s (Codex panes: %s)'
                                               % (line, ', '.join(names) or 'none')}
    state = pane['state']
    command = COMMAND.get((want['want'], state))
    line = SAID[(want['want'], state)]
    name = _label(pane)
    typed = None
    if command:
        steps = []
        caller = (view.get('caller') or {}).get('surface')
        if caller and caller.upper() == pane['terminal']['id'].upper():
            steps += [('wait', 1.0)] + typist.clear_steps(typist.clear_presses(payload.get('prompt') or ''))
        steps += [('text', command), ('key', 'enter')]
        target = dict(terminal, target=pane['terminal']['id'])
        if spawn is not None:
            typed = spawn(target, steps)
        else:
            from pathlib import Path
            log = Path(store.home) / 'logs'
            log.mkdir(parents=True, exist_ok=True)
            typed = typist.spawn(target, steps, str(log / 'codex-voice.log'), home=store.home)
    if speak:
        speak(line)
    return {'decision': 'block', 'reason': 'Orbit: Codex in %s is %s; %s. %s' % (
        name, state, ('typing "%s" there' % command) if command else 'nothing to type', line),
        'codex_voice': {'pane': pane['terminal']['id'], 'state': state, 'want': want['want'], 'command': command,
                        'typed': typed}}


# A voice conversation has no end (the user, 2026-12-21: "코덱스와 그 챗GPT 쪽에서는 보이스가 실시간 리스닝을 하면서 그냥
# 처리를 하기 때문에 끝점을 사실상 알 수 없는 구조잖아", "중간중간에 그냥 바로 저기 이 올빗에서 썸머리를 보낸단 말이지. 이거가
# 서로가 꼬여 있는 형태"): its turns end at every pause, and its own voice says each answer. What Codex writes for one,
# read on 2026-12-21 from the ChatGPT desktop app's Codex 159 (originator "Codex Desktop", a conversation of 7 turns): a
# "realtime_item" line whose payload type is realtime_session_started where it begins and realtime_session_closed where
# it ends, what was said between as transcript_segment lines. One transcript can hold several, one after another.
OPENED = 'realtime_session_started'
CLOSED = 'realtime_session_closed'
FRESH = 600     # seconds: an open one whose transcript has not been written for this long is over (the app quit)


def conversing(path):
    """Whether the Codex transcript at path holds a voice conversation that is open: the last of its realtime session
    lines is a start. False when it cannot be read."""
    state = False
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            for line in handle:
                if OPENED not in line and CLOSED not in line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                payload = item.get('payload') if isinstance(item, dict) else None
                kind = payload.get('type') if isinstance(payload, dict) else None
                if item.get('type') == 'realtime_item' and kind in (OPENED, CLOSED):
                    state = kind == OPENED
    except (OSError, TypeError, ValueError):
        return False
    return state


def sessions(environ=None):
    """Where Codex writes its transcripts: CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl (~/.codex by default)."""
    env = os.environ if environ is None else environ
    return Path(env.get('CODEX_HOME') or '~/.codex').expanduser() / 'sessions'


def conversations(environ=None, now=None, fresh=FRESH):
    """The Codex transcripts (its CLI's /voice, the ChatGPT or Codex desktop app's) with a voice conversation going on
    now: open (conversing) and written within fresh seconds. Only the transcripts written lately are read."""
    now = time.time() if now is None else now
    found = []
    for path in sessions(environ).glob('*/*/*/rollout-*.jsonl'):
        try:
            if now - path.stat().st_mtime > fresh:
                continue
        except OSError:
            continue
        if conversing(path):
            found.append(str(path))
    return sorted(found)
