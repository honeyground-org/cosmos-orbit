#!/usr/bin/env python3
"""Codex's voice conversation switched by saying so (codex_voice.py). Model-free, with a fake cmux (its tree, each
pane's screen, the keys typed) and controls; no real pane is typed into.

① what is asked: talk ("코덱스 말하기 모드", "코덱스 음성 켜", "코덱스 마이크 켜", "codex unmute"), pause ("코덱스 멈춰",
   "코덱스 멈춤 모드로", "코덱스 마이크 꺼", "codex mute"), off ("코덱스 음성 꺼", "Codex stop."), a Codex named first;
   controls: work for the model ("코덱스 설정 파일 고쳐 줘", "코덱스한테 테스트 돌리라고 해", a long sentence ending in
   "코덱스 멈춰")
② the state is read from the bottom of the pane: idle, listening, muted; control: "listening" in the conversation
   above the status line switches nothing
③ which Codex: the one in a voice conversation, the one named, the Codex the prompt came from (its blocked prompt
   emptied first), the pane the keyboard is in, the only one; control: several and none of these types nothing and
   asks by name; a name that matches nothing types nothing
④ only what moves it the way asked is typed: talk off → /voice, talk muted → /voice mute, pause listening → /voice
   mute, off → /voice stop; controls: already listening, already muted, pause or off with no conversation type nothing
⑤ outside cmux nothing is typed and Orbit says why
⑥ the detached typist types "/voice mute" and Enter into that pane through cmux send-panel, never --force; control: a
   pane holding the user's draft refuses it and nothing more is sent
⑦ through the real prompt hook: "코덱스 멈춰" is answered by Orbit (blocked) and typed into the listening Codex;
   control: work for the model is not blocked and nothing is typed
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
for name in ('ORBIT', 'COSMOS_ORBIT', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'TMUX', 'TMUX_PANE',
             'CMUX_SURFACE_ID', 'CMUX_PANEL_ID', 'CMUX_WORKSPACE_ID', 'CMUX_BUNDLED_CLI_PATH', 'CLAUDE_PROJECT_DIR'):
    os.environ.pop(name, None)
os.environ['ORBIT_VOICE'] = 'off'                   # nothing said aloud from this run

from harness import codex_voice  # noqa: E402
from harness.store import Store  # noqa: E402

FAILED = []


def check(label, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + label + ('' if ok else '  ' + str(detail)[:400]))
    if not ok:
        FAILED.append(label)


WORK = Path(tempfile.mkdtemp(prefix='orbit-codex-voice-'))
FAKE = WORK / 'cmux'
FAKE.write_text('''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_CMUX_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
if 'tree' in args:
    print(open(os.environ['FAKE_CMUX_TREE']).read())
    sys.exit(0)
if 'read-screen' in args:
    screens = json.load(open(os.environ['FAKE_CMUX_SCREENS']))
    print(screens.get(args[args.index('--surface') + 1], ''))
    sys.exit(0)
if args and args[0] == 'send-panel' and '--force' not in args:
    if args[args.index('--panel') + 1] in (os.environ.get('FAKE_CMUX_DRAFT') or '').split(','):
        print('Error: the agent prompt holds a draft', file=sys.stderr)
        sys.exit(1)
sys.exit(0)
''')
FAKE.chmod(0o755)
TREE, SCREENS, LOG = WORK / 'tree.json', WORK / 'screens.json', WORK / 'cmux.log'
os.environ.update(FAKE_CMUX_TREE=str(TREE), FAKE_CMUX_SCREENS=str(SCREENS), FAKE_CMUX_LOG=str(LOG))

IDLE = ('>_ OpenAI Codex (v0.172.0)\n  ~/development/projects\n\n> Ask Codex to do anything\n'
        '  GPT-6.2-Astra medium · ~/development/projects\n  ← for agents · ? for shortcuts')
LISTENING = IDLE.replace('? for shortcuts', '● listening · /voice mute · /voice stop')
MUTED = IDLE.replace('? for shortcuts', '○ muted · /voice mute to unmute · /voice stop')
CLAUDE = '> \n  ⏵⏵ bypass permissions on · ? for shortcuts'


def surface(sid, title):
    return {'id': sid, 'type': 'terminal', 'title': title}


SPACES = [{'id': 'WA', 'index': 0, 'title': '브레인', 'panes': [{'id': 'PA', 'surfaces': [surface('A1', '세션 목록')]}]},
          {'id': 'WB', 'index': 1, 'title': '루미 위젯', 'panes': [{'id': 'PB', 'surfaces': [surface('B1', '위젯')]}]},
          {'id': 'WC', 'index': 2, 'title': 'Aeris 통합', 'panes': [{'id': 'PC', 'surfaces': [surface('C1', '오딧')]}]}]


def world(active='A1', **screens):
    owner = next(w['id'] for w in SPACES for p in w['panes'] for s in p['surfaces'] if s['id'] == active)
    TREE.write_text(json.dumps({'active': {'surface_id': active, 'workspace_id': owner, 'window_id': 'W1'},
                                'windows': [{'id': 'W1', 'index': 0, 'current': True, 'workspaces': SPACES}]},
                               ensure_ascii=False))
    SCREENS.write_text(json.dumps(dict({'A1': CLAUDE, 'B1': IDLE, 'C1': IDLE}, **screens), ensure_ascii=False))
    if LOG.exists():
        LOG.unlink()


def env(me='A1', **extra):
    out = dict(os.environ, CMUX_BUNDLED_CLI_PATH=str(FAKE))
    if me:
        out.update(CMUX_SURFACE_ID=me, CMUX_PANEL_ID=me)
    out.update(extra)
    return out


home = WORK / 'home'
store = Store(home)
now = time.strftime('%Y-%m-%dT%H:%M:%S')
for session, host_, target in (('cl-a', 'claude', 'A1'), ('cx-b', 'codex', 'B1'), ('cx-c', 'codex', 'C1')):
    store.db.execute('INSERT INTO terminals (session, host, kind, cli, target, surface, state, at) VALUES '
                     '(?, ?, ?, ?, ?, ?, ?, ?)', (session, host_, 'cmux', str(FAKE), target, target, 'open', now))
store.db.commit()
TYPED = []


def ask(prompt, me='A1', host='claude', **extra):
    del TYPED[:]
    said = []
    out = codex_voice.on_prompt(store, {'prompt': prompt, 'session_id': 's-' + me}, host, env(me, **extra),
                                speak=said.append, spawn=lambda target, steps: TYPED.append((target['target'], steps))
                                or 1)
    return out, said


def typed():
    return [(pane, [value for kind, value in steps if kind == 'text']) for pane, steps in TYPED]


# ① what is asked
for said, want, name in (('코덱스 말하기 모드', 'talk', None), ('코덱스 말하기 모드로 바꿔 줘', 'talk', None),
                         ('코덱스 음성 켜', 'talk', None), ('코덱스 마이크 켜 줘', 'talk', None), ('codex unmute', 'talk', None),
                         ('코덱스 멈춰', 'pause', None), ('음, 코덱스, 멈춰.', 'pause', None), ('코덱스 멈춤 모드로', 'pause', None),
                         ('코덱스 마이크 꺼', 'pause', None), ('codex mute', 'pause', None), ('코덱스 음성 꺼', 'off', None),
                         ('Codex stop.', 'off', None), ('루미 위젯 코덱스 멈춰', 'pause', '루미 위젯')):
    check('① "%s" asks %s%s' % (said, want, ' of ' + name if name else ''),
          codex_voice.asked(said) == {'want': want, 'name': name}, codex_voice.asked(said))
for said in ('코덱스 설정 파일 고쳐 줘', '코덱스한테 테스트 돌리라고 해', '코덱스 업데이트 해 줘',
             '이 함수 실행하는 코덱스 멈춰 주고 결과를 알려줘', '지금 돌고 있는 긴 작업의 코덱스 멈춰'):
    check('① control: "%s" goes on to the model' % said, codex_voice.asked(said) is None, codex_voice.asked(said))

# ② the state
check('② idle Codex: off', codex_voice.state_of(IDLE) == 'off')
check('② listening', codex_voice.state_of(LISTENING) == 'listening')
check('② muted', codex_voice.state_of(MUTED) == 'muted')
talked = 'Codex: the word listening is in my answer\n' + '\n'.join('line %d' % i for i in range(12)) + '\n' + IDLE
check('② control: "listening" in the conversation above the status line is not read', codex_voice.state_of(talked)
      == 'off')

# ③ which Codex, ④ what is typed
world('A1', C1=LISTENING)
out, said = ask('코덱스 멈춰')
check('③ the one Codex in a voice conversation (C1), asked from a Claude pane: /voice mute typed there',
      typed() == [('C1', ['/voice mute'])] and out['decision'] == 'block', (typed(), out))
check('③ ... and said', said and said[0].startswith('코덱스 마이크를 끌게요'), said)
world('A1')
out, said = ask('루미 위젯 코덱스 말하기 모드로')
check('③ the Codex named (루미 위젯, idle): /voice starts its conversation', typed() == [('B1', ['/voice'])], typed())
world('A1')
out, said = ask('Aeris 코덱스 음성 켜')
check('③ named by its workspace (Aeris 통합): C1', typed() == [('C1', ['/voice'])], typed())
world('A1')
out, said = ask('없는이름 코덱스 멈춰')
check('③ control: a name that matches no Codex types nothing and says so', typed() == []
      and '못 찾았어요' in said[0], (typed(), said))
world('C1', C1=LISTENING)
out, said = ask('코덱스 멈춰', me='C1', host='codex')
steps = TYPED[0][1] if TYPED else []
check('③ said to Codex itself (C1): typed there, the blocked prompt emptied first (ctrl+u) and then /voice mute',
      TYPED and TYPED[0][0] == 'C1' and steps[0] == ('wait', 1.0) and steps[1][0] == 'clear'
      and steps[2:] == [('text', '/voice mute'), ('key', 'enter')], TYPED)
world('B1')
out, said = ask('코덱스 음성 켜')
check('③ none in a conversation: the Codex the keyboard is in (B1)', typed() == [('B1', ['/voice'])], typed())
world('A1')
out, said = ask('코덱스 음성 켜')
check('③ control: two Codex panes, none in a conversation, the keyboard in Claude: nothing typed, asked by name',
      typed() == [] and '어느 코덱스인가요' in said[0] and '루미 위젯' in said[0] and 'Aeris' in said[0], (typed(), said))
only = SPACES[:2]
SPACES[:] = only
world('A1')
out, said = ask('코덱스 음성 켜')
check('③ the only Codex pane', typed() == [('B1', ['/voice'])], typed())
SPACES.append({'id': 'WC', 'index': 2, 'title': 'Aeris 통합', 'panes': [{'id': 'PC', 'surfaces': [surface('C1', '오딧')]}]})

for want, screen, expect, words in (('코덱스 말하기 모드', MUTED, ['/voice mute'], '다시 켤게요'),
                                    ('코덱스 말하기 모드', LISTENING, [], '이미 듣고'),
                                    ('코덱스 멈춰', MUTED, [], '이미 멈춤'),
                                    ('코덱스 음성 꺼', LISTENING, ['/voice stop'], '끌게요'),
                                    ('코덱스 음성 꺼', MUTED, ['/voice stop'], '끌게요')):
    world('A1', C1=screen)
    out, said = ask(want)
    state = codex_voice.state_of(screen)
    check('④ %s while %s: %s' % (want, state, expect or 'nothing typed'),
          typed() == ([('C1', expect)] if expect else []) and words in said[0], (typed(), said))
world('B1')
for want, words in (('코덱스 멈춰', '꺼져 있어요'), ('코덱스 음성 꺼', '이미 꺼져')):
    out, said = ask(want)
    check('④ control: %s with no conversation types nothing' % want, typed() == [] and words in said[0], (typed(), said))
world('B1')
out, _ = ask('코덱스 설정 파일 고쳐 줘')
check('④ control: work for the model is not answered (None), nothing read or typed', out is None and typed() == []
      and not LOG.exists())

# ⑤ outside cmux
out = codex_voice.on_prompt(store, {'prompt': '코덱스 멈춰'}, 'claude', {'PATH': '/usr/bin:/bin'}, speak=None,
                            spawn=lambda *a: TYPED.append(a))
check('⑤ outside cmux: nothing typed, Orbit says it needs cmux', out['decision'] == 'block' and 'cmux' in out['reason'])


# ⑥ the detached typist
def sent(wait=8.0, want=2):
    deadline = time.time() + wait
    while time.time() < deadline:
        rows = [json.loads(l) for l in LOG.read_text().splitlines()] if LOG.exists() else []
        keys = [r for r in rows if r and r[0] in ('send-panel', 'send-key-panel')]
        if len(keys) >= want:
            return keys
        time.sleep(0.1)
    return keys


world('A1', C1=LISTENING)
os.environ['CMUX_BUNDLED_CLI_PATH'] = str(FAKE)
out = codex_voice.on_prompt(store, {'prompt': '코덱스 멈춰', 'session_id': 's-A1'}, 'claude', env('A1'))
keys = sent()
check('⑥ the typist types "/voice mute" and Enter into C1 through cmux, never --force',
      keys == [['send-panel', '--panel', 'C1', '--', '/voice mute'], ['send-key-panel', '--panel', 'C1', 'enter']],
      keys)
world('A1', C1=LISTENING)
os.environ['FAKE_CMUX_DRAFT'] = 'C1'
out = codex_voice.on_prompt(store, {'prompt': '코덱스 멈춰', 'session_id': 's-A1'}, 'claude', env('A1'))
keys = sent(want=1)
time.sleep(1.0)
keys = sent(wait=0.2, want=9)
check("⑥ control: a pane holding the user's draft refuses the text, which is not forced, and no Enter follows",
      keys == [['send-panel', '--panel', 'C1', '--', '/voice mute']], keys)
os.environ.pop('FAKE_CMUX_DRAFT')
os.environ.pop('CMUX_BUNDLED_CLI_PATH')


# ⑦ through the real prompt hook
def hook(payload, environ):
    return subprocess.run([sys.executable, '-m', 'harness.cli', '--home', str(home), 'hook', 'prompt', '--host',
                           'claude'], input=json.dumps(payload), capture_output=True, text=True, timeout=60,
                          env=dict(environ, PYTHONPATH=str(ROOT)), cwd=str(WORK))


world('A1', C1=LISTENING)
done = hook({'session_id': 'h-1', 'cwd': str(WORK), 'prompt': '코덱스 멈춰'}, env('A1', CLAUDE_CODE_ENTRYPOINT='cli'))
out = json.loads(done.stdout or '{}')
keys = sent()
check('⑦ through the prompt hook: "코덱스 멈춰" is answered by Orbit (blocked) and /voice mute typed into C1',
      out.get('decision') == 'block' and '/voice mute' in out.get('reason', '') and 'codex_voice' not in out
      and ['send-panel', '--panel', 'C1', '--', '/voice mute'] in keys, (done.stdout, done.stderr[-400:], keys))
world('A1', C1=LISTENING)
done = hook({'session_id': 'h-2', 'cwd': str(WORK), 'prompt': '코덱스 설정 파일 고쳐 줘'},
            env('A1', CLAUDE_CODE_ENTRYPOINT='cli'))
time.sleep(1.0)
check('⑦ control: work for the model is not blocked and nothing is typed', '"block"' not in done.stdout
      and not [r for r in sent(wait=0.2, want=1) if r[0] == 'send-panel'], done.stdout)

store.close()
print('\n%d failed' % len(FAILED) if FAILED else '\nall passed')
sys.exit(1 if FAILED else 0)
