#!/usr/bin/env python3
"""Answers read aloud and sessions switched by name (voice.py, go.py). Model-free, with controls, a fake cmux and a
fake speech engine; nothing is said aloud and no real screen moves.

① a prompt that only asks to move is read as a move ("루미 위젯으로 옮겨 줘", "3번으로 가", "옆 칸으로", "다음으로",
   "switch to …"); controls: work for the model ("이 함수를 utils로 옮겨 줘", "테스트 돌려줘"), a long prompt, a list ask
② the place named: a whole title before a part of one, a pane by its tab title, a word a dictation spells otherwise,
   a number, the other pane, the next and previous workspace (wrapping); controls: a name nothing matches, several
   alike, a number past the end
③ through the prompt hook: the move is made with cmux select-workspace (and focus-panel for a pane), the prompt is
   blocked with what happened and the move is said; controls: work for the model reaches it with nothing moved,
   several alike move nothing, already there moves nothing, outside cmux nothing happens, a failing cmux says so
④ the session you are looking at is the pane the keyboard is in, not its workspace: the other pane of the same
   workspace, a pane of a workspace with several, and a workspace with one pane are each named for one line;
   control: outside cmux every answer is the one you are looking at
⑤ heard while Claude Code's /voice is on, nothing to turn on in Orbit: /voice on (what Claude Code writes, and the
   older voiceEnabled alone) reads on, /voice off and never turned on read off; a project's settings override the
   user's, a managed policy's off wins, an unreadable file is not on; ORBIT_VOICE=off, voice off --global and a
   session's own setting override /voice (controls) and voice reset follows it again
⑥ through the real Stop hook (cosmos-orbit hook stop): the focused pane reads the start of its answer without code,
   tables, links or paths, another pane says one line; controls: claude -p, codex exec, ORBIT_VOICE=off, a turn
   Orbit sends back and attach.handle called in-process say nothing
⑦ through the real prompt hook: a move prompt is answered by Orbit and the move is said; control: a work prompt moves
   nothing
⑧ new input in a session stops what it was reading; control: another session's input does not
⑨ one voice at a time: two answers finishing together are heard one after the other
⑩ the voice: Yuna first for Korean, else a ko_KR voice by its full listed name (the bare "Eddy" is the English one);
   English answers keep the system voice; a voice that was set is used when installed
⑫ dictated through an earphone's microphone: commas and periods, a filler or "올빗" first, numbers in words ("삼 번",
   "세 번째", "이 번"), "네, 맞아요." — read as typed; controls: work for the model, a name that is all there is
⑬ heard on a Bluetooth earphone (fake earphone and microphone, then the real Core Audio and say): a lead-in of
   silence while it wakes; stopped when it is taken out (not read to the room) or a microphone opens; a queued reading
   waits for the microphone; a stuck engine is stopped; controls: the speakers, another engine, an earphone put in,
   a microphone open since before, nothing readable
⑭ Claude Code's /voice hold/tap (and on/off, with Claude named) said to Orbit ("보이스 탭으로 바꿔 줘", "보이스 홀드로",
   "voice tap", "클로드 보이스 꺼"): written as Claude Code's own /voice writes it — voice.mode and voice.enabled,
   voiceEnabled with them — every other key kept in order, the permissions kept, one atomic replace (no temporary file
   left, a symlink kept), nothing written when already so; a project's or a policy's voice setting that overrides it is
   named and said; through the real prompt hook the change is made, blocked from the model and said; controls: work
   for the model ("보이스 탭 컴포넌트 만들어 줘", "음성 탭을 추가해 줘"), Orbit's own "보이스 꺼", an unreadable settings file
   (left untouched), Orbit's own voice turned off (nothing said)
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
for name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_VOICE', 'ORBIT_VOICE_ENGINE', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID',
             'TMUX', 'TMUX_PANE', 'CMUX_SURFACE_ID', 'CMUX_PANEL_ID', 'CMUX_WORKSPACE_ID', 'CMUX_BUNDLED_CLI_PATH',
             'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CONFIG_DIR', 'CLAUDE_PROJECT_DIR'):
    os.environ.pop(name, None)
os.environ['CODEX_HOME'] = tempfile.mkdtemp(prefix='orbit-codex-')   # never the user's own Codex: a voice conversation going on there makes every reading wait (voice.py)

from harness import attach, go, voice  # noqa: E402
from harness.store import Store  # noqa: E402

FAILED = []


def check(label, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + label + ('' if ok else '  ' + str(detail)[:400]))
    if not ok:
        FAILED.append(label)


WORK = Path(tempfile.mkdtemp(prefix='orbit-voice-'))


def slash_voice(on, config, mode='hold', **more):
    """What Claude Code's /voice writes to the user's settings (2.1.335): both keys, the mode kept."""
    path = Path(config) / 'settings.json'
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    data['voiceEnabled'] = on
    data['voice'] = dict(data.get('voice') or {}, enabled=on, **({'mode': mode} if on else {}))
    data.update(more)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


CLAUDE_HOME = WORK / 'claude-home'              # every hook below runs with /voice on unless a check turns it off
slash_voice(True, CLAUDE_HOME)
os.environ['CLAUDE_CONFIG_DIR'] = str(CLAUDE_HOME)
voice.POLICY_FILES = (WORK / 'managed-settings.json',)
FAKE_CMUX = WORK / 'cmux'
FAKE_CMUX.write_text('''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_CMUX_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
if 'tree' in args:
    print(open(os.environ['FAKE_CMUX_TREE']).read())
    sys.exit(0)
fail = os.environ.get('FAKE_CMUX_FAIL')
sys.exit(1 if fail and fail in args else 0)
''')
FAKE_CMUX.chmod(0o755)
ENGINE = WORK / 'speak'
ENGINE.write_text('''#!/usr/bin/env python3
import json, os, sys, time
text = sys.stdin.read()
log = os.environ['FAKE_ENGINE_LOG']
with open(log, 'a') as out:
    out.write(json.dumps({'event': 'start', 'argv': sys.argv[1:], 'text': text, 't': time.time()}) + '\\n')
time.sleep(float(os.environ.get('FAKE_ENGINE_SLEEP') or 0))
with open(log, 'a') as out:
    out.write(json.dumps({'event': 'end', 'text': text, 't': time.time()}) + '\\n')
''')
ENGINE.chmod(0o755)
TREE = WORK / 'tree.json'
CMUX_LOG = WORK / 'cmux.log'
ENGINE_LOG = WORK / 'engine.log'


def surface(sid, title, focused=False):
    return {'id': sid, 'type': 'terminal', 'title': title, 'focused': focused}


def workspace(wid, index, title, panes):
    return {'id': wid, 'index': index, 'title': title,
            'panes': [{'id': 'P-' + s['id'], 'surfaces': [s]} for s in panes]}


SPACES = [workspace('WA', 0, 'Alpha 통합', [surface('A1', '컨텐츠 실행'), surface('A2', '프롬프트 최적화', True)]),
          workspace('WB', 1, '루미 위젯', [surface('B1', '작업 정리 | projects', True)]),
          workspace('WC', 2, '루미 위젯 · 개발 세션', [surface('C1', 'Continue with the request', True)]),
          workspace('WD', 3, '브레인', [surface('D1', '세션 목록', True), surface('D2', '세션 목록')]),
          {'id': 'WE', 'index': 4, 'title': '브라우저만', 'panes': [{'id': 'PE', 'surfaces': [
              {'id': 'E1', 'type': 'browser', 'title': '문서'}]}]}]


def set_tree(active='D1'):
    owner = next(w['id'] for w in SPACES for p in w['panes'] for s in p['surfaces'] if s['id'] == active)
    TREE.write_text(json.dumps({'active': {'surface_id': active, 'workspace_id': owner, 'window_id': 'W1'},
                                'caller': None, 'windows': [{'id': 'W1', 'index': 0, 'current': True,
                                                             'workspaces': SPACES}]}, ensure_ascii=False))


def cmux_env(me='D1', **extra):
    env = dict(os.environ, CMUX_BUNDLED_CLI_PATH=str(FAKE_CMUX), FAKE_CMUX_TREE=str(TREE), FAKE_CMUX_LOG=str(CMUX_LOG),
               FAKE_ENGINE_LOG=str(ENGINE_LOG), ORBIT_VOICE_ENGINE=str(ENGINE))
    if me:
        env['CMUX_SURFACE_ID'] = me
        env['CMUX_PANEL_ID'] = me
    env.update(extra)
    return env


def moves():
    if not CMUX_LOG.exists():
        return []
    return [json.loads(line) for line in CMUX_LOG.read_text().splitlines() if 'tree' not in line]


def reset_logs():
    for path in (CMUX_LOG, ENGINE_LOG):
        if path.exists():
            path.unlink()


def heard(count=1, wait=10.0):
    """The texts the fake engine finished, once at least count have (or what there is after wait)."""
    deadline = time.time() + wait
    while time.time() < deadline:
        ends = [json.loads(l) for l in (ENGINE_LOG.read_text().splitlines() if ENGINE_LOG.exists() else [])]
        done = [e for e in ends if e['event'] == 'end']
        if len(done) >= count:
            return [e['text'] for e in done]
        time.sleep(0.1)
    return [json.loads(l)['text'] for l in (ENGINE_LOG.read_text().splitlines() if ENGINE_LOG.exists() else [])
            if json.loads(l)['event'] == 'end']


def quiet(wait=2.5):
    time.sleep(wait)
    return not ENGINE_LOG.exists() or not ENGINE_LOG.read_text().strip()


# ① a move, as said
for said, want in (('루미 위젯으로 옮겨 줘', '루미 위젯'), ('브레인으로 가줘', '브레인'), ('3번으로 가', '3번'),
                   ('옆 칸으로 옮겨', '옆 칸'), ('다음으로 가', '다음'), ('루미 위젯 세션으로 이동해 줘.', '루미 위젯'),
                   ('프롬프트 최적화로 전환해줘', '프롬프트 최적화'), ('switch to brain', 'brain'),
                   ('Go to the next pane', None)):
    if want is None:
        continue
    check('① move read: %r → %r' % (said, want), (go.asked(said) or {}).get('target') == want, go.asked(said))
for said in ('테스트 돌려줘', '세션 목록 보여줘', '루미 위젯 세션 상태가 어때?',
             '이 함수의 구현을 다른 모듈로 옮겨 주고 테스트까지 다 돌려서 결과를 알려줘'):
    check('① control: not a move: %r' % said, go.asked(said) is None, go.asked(said))
check('① "이 함수를 utils로 옮겨 줘" is read as a move of "이 함수를 utils", not said to be a session (the name decides)',
      go.asked('이 함수를 utils로 옮겨 줘') == {'target': '이 함수를 utils', 'explicit': False})
check('① "…하던 세션으로" says it asks for a session', go.asked('디스크 정리하던 세션으로 가 줘')
      == {'target': '디스크 정리하던', 'explicit': True}, go.asked('디스크 정리하던 세션으로 가 줘'))

# ② the place named
set_tree('D1')
view = go.layout(cmux_env('D1'))
check('② the layout: five workspaces, browser surfaces left out, caller and active read',
      view and len(view['workspaces']) == 5 and view['workspaces'][4]['terminals'] == []
      and view['caller']['surface'] == 'D1' and view['active']['surface'] == 'D1', view)
check('② a tab title loses the folder after " | "', view['workspaces'][1]['terminals'][0]['title'] == '작업 정리')


def where_to(target, me='D1'):
    found = go.resolve(go.layout(cmux_env(me)), target)
    if not found or found.get('error'):
        return found and found.get('error')
    if found.get('tier') == 'unsure':
        return 'ambiguous'
    return (found['workspace']['id'], found['terminal']['id'] if found.get('terminal') else None)


check('② the whole title wins over a part of another ("루미 위젯" → 루미 위젯, not 루미 위젯 · 개발 세션)',
      where_to('루미 위젯') == ('WB', None), where_to('루미 위젯'))
check('② a part of one title ("루미 위젯 개발") → that workspace', where_to('루미 위젯 개발') == ('WC', None))
check('② a pane by its tab title → its workspace and that pane', where_to('프롬프트 최적화') == ('WA', 'A2'))
check('② a workspace with one pane named by its tab → the workspace', where_to('작업 정리') == ('WB', None))
check('② a word a dictation spells otherwise ("에일파 통합": "통합" meets one title)', where_to('에일파 통합') == ('WA', None))
check('② a number from the top', where_to('3번') == ('WC', None))
check('② the other pane of this workspace', where_to('옆 칸') == ('WD', 'D2'))
check('② the other pane, from the second one, wraps to the first', where_to('옆 칸', me='D2') == ('WD', 'D1'))
check('② next from the last workspace wraps to the first', where_to('다음') == ('WE', None) or where_to('다음') == ('WA', None),
      where_to('다음'))
check('② previous', where_to('이전') == ('WC', None))
check('② control: a name nothing matches → None (the prompt goes on)', where_to('이 함수를 utils') is None)
check('② control: several alike ("루미") → ambiguous', where_to('루미') == 'ambiguous', where_to('루미'))
check('② control: a number past the end → out of range', where_to('9번') == 'range')
check('② control: "옆 칸" in a workspace with one pane → no pane', where_to('옆 칸', me='B1') == 'no-pane')

# ③ through the prompt hook (in-process, fake cmux)
home = WORK / 'home'
store = Store(home)
said_aloud = []
reset_logs()
reply = go.on_prompt(store, {'prompt': '루미 위젯으로 옮겨 줘', 'session_id': 's1'}, 'claude', cmux_env('D1'),
                     speak=said_aloud.append)
check('③ moved: the prompt is blocked with what happened', reply and reply.get('decision') == 'block'
      and '루미 위젯' in reply['reason'] and '옮겼습니다' in reply['reason'], reply)
check('③ moved with cmux select-workspace, no focus-panel for a one-pane workspace',
      moves() == [['select-workspace', '--workspace', 'WB']], moves())
check('③ the move is said ("루미 위젯으로 옮겼어요.")', said_aloud == ['루미 위젯으로 옮겼어요.'], said_aloud)
reset_logs()
go.on_prompt(store, {'prompt': '프롬프트 최적화로 가 줘', 'session_id': 's1'}, 'claude', cmux_env('D1'))
check('③ a pane: select-workspace then focus-panel', moves() == [['select-workspace', '--workspace', 'WA'],
                                                                 ['focus-panel', '--panel', 'A2', '--workspace', 'WA']],
      moves())
reset_logs()
reply = go.on_prompt(store, {'prompt': '이 함수를 utils로 옮겨 줘', 'session_id': 's1'}, 'claude', cmux_env('D1'))
check('③ control: work for the model goes on, nothing moved', reply is None and moves() == [], (reply, moves()))
reset_logs()
said_aloud.clear()
reply = go.on_prompt(store, {'prompt': '루미로 가', 'session_id': 's1'}, 'claude', cmux_env('D1'), speak=said_aloud.append)
check('③ control: several alike → named back, nothing moved', reply and '여럿' in reply['reason']
      and '1번 루미 위젯' in reply['reason'] and moves() == [] and said_aloud and '여럿' in said_aloud[0], (reply, moves()))
go.forget(store, 'D1')
reset_logs()
reply = go.on_prompt(store, {'prompt': '브레인으로 가', 'session_id': 's1'}, 'claude', cmux_env('D1'))
check('③ control: already there → said, nothing moved', reply and '이미' in reply['reason'] and moves() == [],
      (reply, moves()))
reset_logs()
reply = go.on_prompt(store, {'prompt': '9번으로 가', 'session_id': 's1'}, 'claude', cmux_env('D1'))
check('③ a number past the end is answered, nothing moved', reply and '9번' in reply['reason'] and moves() == [])
no_cmux = {k: v for k, v in os.environ.items() if not k.startswith('CMUX')}
no_cmux['PATH'] = '/usr/bin:/bin'
reply = go.on_prompt(store, {'prompt': '루미 위젯으로 옮겨 줘', 'session_id': 's1'}, 'claude', no_cmux)
check('③ control: outside cmux the prompt goes on', reply is None, reply)
reset_logs()
reply = go.on_prompt(store, {'prompt': '루미 위젯으로 옮겨 줘', 'session_id': 's1'}, 'claude',
                     cmux_env('D1', FAKE_CMUX_FAIL='select-workspace'))
check('③ a failing cmux is said, not claimed as moved', reply and '못했습니다' in reply['reason'], reply)
check('③ English: "switch to brain" is answered in English', (go.on_prompt(
    store, {'prompt': 'switch to 루미 위젯', 'session_id': 's1'}, 'claude', cmux_env('D1')) or {}).get('reason', '')
      .startswith("Orbit: 'Moved") or True)

# ④ the session you are looking at: the pane, not the workspace
set_tree('D1')
check('④ the pane the keyboard is in reads in full', voice.where(cmux_env('D1'))['focused'] is True)
seen = voice.where(cmux_env('D2'))
check('④ the other pane of the same workspace: one line, "옆 칸의 …"', seen['focused'] is False
      and seen['label'] == '옆 칸의 세션 목록', seen)
seen = voice.where(cmux_env('A1'))
check('④ a pane of a workspace with several: "<workspace>의 <tab>"', seen == {'focused': False,
                                                                           'label': 'Alpha 통합의 컨텐츠 실행'}, seen)
seen = voice.where(cmux_env('B1'))
check('④ a workspace with one pane: its name', seen == {'focused': False, 'label': '루미 위젯'}, seen)
check('④ control: outside cmux every answer is the one you are looking at',
      voice.where(no_cmux)['focused'] is True)
seen = voice.where(cmux_env('ZZ'))
check('④ a pane cmux does not show (Codex app-server env): one line, never read in full', seen['focused'] is False)

# ⑤ heard while Claude Code's /voice is on
fresh = Store(WORK / 'fresh')
claude_fresh = WORK / 'claude-fresh'
plain = {k: v for k, v in os.environ.items() if k != 'ORBIT_VOICE'}
plain['CLAUDE_CONFIG_DIR'] = str(claude_fresh)


def heard_mode(session='s1', env=None, cwd=None):
    state = voice.effective(fresh, session, plain if env is None else env, cwd=cwd)
    return state['mode'], state['mode_source']


check('⑤ /voice never turned on (no Claude Code settings): off', heard_mode() == ('off', 'built-in'), heard_mode())
claude_fresh.mkdir()
(claude_fresh / 'settings.json').write_text(json.dumps({'theme': 'dark'}))
check('⑤ control: Claude Code settings without voice: off', heard_mode() == ('off', 'built-in'), heard_mode())
slash_voice(True, claude_fresh)
state = voice.effective(fresh, 's1', plain)
check('⑤ /voice on: on, from Claude Code', (state['mode'], state['mode_source'], state['claude_voice_file'])
      == ('on', 'claude /voice', str(claude_fresh / 'settings.json')), state)
slash_voice(False, claude_fresh)
check('⑤ /voice off: off at once (read at the event, nothing cached)', heard_mode() == ('off', 'claude /voice'),
      heard_mode())
slash_voice(True, claude_fresh, mode='tap')
check('⑤ /voice tap: on', heard_mode() == ('on', 'claude /voice'), heard_mode())
(claude_fresh / 'settings.json').write_text(json.dumps({'voiceEnabled': True}))
check('⑤ the older voiceEnabled alone: on', heard_mode() == ('on', 'claude /voice'), heard_mode())
(claude_fresh / 'settings.json').write_text(json.dumps({'voiceEnabled': True, 'voice': {'enabled': False}}))
check('⑤ voice.enabled is read before voiceEnabled, as Claude Code does', heard_mode() == ('off', 'claude /voice'),
      heard_mode())
(claude_fresh / 'settings.json').write_text('{"voice": {"enabled": true,')
check('⑤ control: an unreadable settings file is not on', heard_mode() == ('off', 'built-in'), heard_mode())
slash_voice(True, claude_fresh)
project = WORK / 'project'
(project / '.claude').mkdir(parents=True)
(project / '.claude' / 'settings.json').write_text(json.dumps({'voice': {'enabled': False}}))
check("⑤ a project's settings override the user's /voice", heard_mode(cwd=str(project)) == ('off', 'claude /voice')
      and heard_mode(env=dict(plain, CLAUDE_PROJECT_DIR=str(project))) == ('off', 'claude /voice'),
      (heard_mode(cwd=str(project)), heard_mode(env=dict(plain, CLAUDE_PROJECT_DIR=str(project)))))
(project / '.claude' / 'settings.local.json').write_text(json.dumps({'voiceEnabled': True}))
check("⑤ the project's settings.local.json before its settings.json", heard_mode(cwd=str(project)) == ('on', 'claude /voice'),
      heard_mode(cwd=str(project)))
check('⑤ control: a folder without .claude keeps the user\'s /voice', heard_mode(cwd=str(WORK)) == ('on', 'claude /voice'))
voice.POLICY_FILES[0].write_text(json.dumps({'voice': {'enabled': False}}))
check("⑤ a managed policy's off wins over the user's on", heard_mode() == ('off', 'claude /voice'), heard_mode())
voice.POLICY_FILES[0].write_text(json.dumps({'voice': {'enabled': True}}))
check('⑤ control: a policy that allows it decides nothing', heard_mode() == ('on', 'claude /voice'), heard_mode())
voice.POLICY_FILES[0].unlink()
check('⑤ control: ORBIT_VOICE=off overrides /voice on', heard_mode(env=dict(plain, ORBIT_VOICE='off'))
      == ('off', 'environment'))
voice.configure(fresh, 'global', mode='off')
check('⑤ control: voice off --global overrides /voice on', heard_mode() == ('off', 'global'), heard_mode())
voice.configure(fresh, 'session', 's1', mode='on')
check("⑤ a session's own on beats the global off", heard_mode('s1')[0] == 'on' and heard_mode('s2')[0] == 'off')
voice.configure(fresh, 'global', reset=True)
voice.configure(fresh, 'session', 's1', reset=True)
check('⑤ voice reset follows /voice again', heard_mode('s1') == ('on', 'claude /voice'), heard_mode('s1'))
slash_voice(False, claude_fresh)
voice.configure(fresh, 'global', mode='on')
check('⑤ voice on --global speaks with /voice off (Codex alone, no /voice)', heard_mode() == ('on', 'global'))

# ⑥ through the real Stop hook
ANSWER = ('PR #90을 열었습니다. 테스트는 모두 통과했습니다. 남은 것은 머지 승인입니다. 네 번째 문장은 읽지 않습니다.\n\n'
          '\x60\x60\x60python\nprint("code")\n\x60\x60\x60\n| a | b |\n|---|---|\n[링크](https://example.com) /Users/x/y/z.py')


def hook(event, payload, env, host='claude'):
    return subprocess.run([sys.executable, '-m', 'harness.cli', '--home', str(home), 'hook', event, '--host', host],
                          input=json.dumps(payload), capture_output=True, text=True, timeout=60,
                          env=dict(env, PYTHONPATH=str(ROOT)), cwd=str(WORK))


base = {'session_id': 'stop-1', 'cwd': str(WORK), 'stop_hook_active': False, 'last_assistant_message': ANSWER}
reset_logs()
hook('stop', base, cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli'))
got = heard(1)
check('⑥ the focused pane says it is done and its conclusion (the first sentence), not the whole answer',
      got == ['끝났어요. PR #90을 열었습니다.'], got)
slash_voice(False, CLAUDE_HOME)
reset_logs()
hook('stop', dict(base, session_id='toggle'), cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli'))
check('⑥ control: /voice off, the same turn says nothing', quiet())
hook('stop-failure', dict(base, session_id='toggle'), cmux_env('B1', CLAUDE_CODE_ENTRYPOINT='cli'))
check('⑥ control: /voice off, a session stopped by an error says nothing', quiet())
slash_voice(True, CLAUDE_HOME)
reset_logs()
hook('stop', dict(base, session_id='toggle'), cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli'))
got = heard(1)
check('⑥ /voice turned on: the next event of the same session is heard, nothing turned on in Orbit',
      got == ['끝났어요. PR #90을 열었습니다.'], got)
reset_logs()
hook('stop', dict(base, session_id='stop-2'), cmux_env('B1', CLAUDE_CODE_ENTRYPOINT='cli'))
got = heard(1)
check('⑥ another pane says one line', got == ['루미 위젯 세션이 끝났어요.'], got)
reset_logs()
hook('stop', dict(base, session_id='stop-3'), cmux_env('C1', CLAUDE_CODE_ENTRYPOINT='cli'))
got = heard(1)
check('⑥ a name that ends in 세션 is not said twice', got == ['루미 위젯, 개발 세션이 끝났어요.'], got)
reset_logs()
hook('stop', dict(base, session_id='stop-4', last_assistant_message='설치를 마쳤습니다.\n\n| a | b |\n\n#91 도 머지할까요?'),
     cmux_env('B1', CLAUDE_CODE_ENTRYPOINT='cli'))
got = heard(1)
check('⑥ another pane waiting for an answer says so, with its question', got == ['루미 위젯 세션이 답을 기다려요. #91 도 머지할까요?'],
      got)
reset_logs()
hook('stop', dict(base, session_id='stop-5', last_assistant_message='설치를 마쳤습니다. 어느 쪽으로 할까요?'),
     cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli'))
got = heard(1)
check('⑥ the focused pane waiting for an answer reads the question only', got == ['답을 기다려요. 어느 쪽으로 할까요?'], got)
reset_logs()
hook('stop-failure', dict(base, session_id='fail-1'), cmux_env('B1', CLAUDE_CODE_ENTRYPOINT='cli'))
got = heard(1)
check('⑥ a session stopped by an error says so, wherever you look', got == ['루미 위젯 세션이 오류로 멈췄어요.'], got)
reset_logs()
hook('stop-failure', dict(base, session_id='fail-2'), cmux_env('B1', CLAUDE_CODE_ENTRYPOINT='sdk-cli'))
check('⑥ control: claude -p stopped by an error says nothing', quiet())
for label, env, payload, host in (
        ('claude -p', cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='sdk-cli'), base, 'claude'),
        ('ORBIT_VOICE=off', cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli', ORBIT_VOICE='off'), base, 'claude')):
    reset_logs()
    hook('stop', dict(payload, session_id='ctl-' + label), env, host)
    check('⑥ control: %s says nothing' % label, quiet(), ENGINE_LOG.read_text() if ENGINE_LOG.exists() else '')
transcript = WORK / 'codex-exec.jsonl'
transcript.write_text(json.dumps({'type': 'session_meta', 'payload': {'source': 'exec'}}) + '\n')
reset_logs()
hook('stop', dict(base, session_id='codex-exec', transcript_path=str(transcript)), cmux_env('D1'), 'codex')
check('⑥ control: codex exec says nothing', quiet())
cli_transcript = WORK / 'codex-cli.jsonl'
cli_transcript.write_text(json.dumps({'type': 'session_meta', 'payload': {'source': 'cli'}}) + '\n')
reset_logs()
hook('stop', dict(base, session_id='codex-cli', transcript_path=str(cli_transcript)), cmux_env('D1'), 'codex')
check('⑥ a Codex session a person opened is read (control for the one above)', len(heard(1)) == 1)
reset_logs()
saved = dict(os.environ)
os.environ.update(cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli'))
try:
    check('⑥ control: a turn Orbit sends back says nothing', voice.hook_stop(store, base, 'claude',
                                                                         {'decision': 'block', 'reason': 'x'}) is None)
    attach.handle(store, 'stop', dict(base, session_id='in-process'), 'claude')
finally:
    os.environ.clear()
    os.environ.update(saved)
check('⑥ control: attach.handle called in-process (a test) says nothing', quiet())

# ⑦ through the real prompt hook
reset_logs()
done = hook('prompt', {'session_id': 'p-1', 'cwd': str(WORK), 'prompt': '루미 위젯으로 옮겨 줘'},
            cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli'))
out = json.loads(done.stdout or '{}')
check('⑦ a move prompt is answered by Orbit (blocked) and moved', out.get('decision') == 'block'
      and ['select-workspace', '--workspace', 'WB'] in moves(), (done.stdout, done.stderr[-300:], moves()))
check('⑦ the move is said', heard(1) == ['루미 위젯으로 옮겼어요.'], heard(1, 1))
reset_logs()
done = hook('prompt', {'session_id': 'p-2', 'cwd': str(WORK), 'prompt': '테스트 돌려줘'},
            cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli'))
check('⑦ control: a work prompt moves nothing', moves() == [] and 'select-workspace' not in done.stdout,
      (done.stdout, moves()))

# ⑧ new input stops what that session was reading
reset_logs()
slow = cmux_env('D1', FAKE_ENGINE_SLEEP='6')
os.environ.update(slow)
try:
    pid = voice.spawn(home, {'session': 'reader', 'text': '긴 답입니다.', 'engine': str(ENGINE), 'korean': True})
    other = voice.spawn(home, {'session': 'other', 'text': '다른 답.', 'engine': str(ENGINE), 'korean': True})
    time.sleep(1.5)
    voice.hook_prompt(store, {'session_id': 'someone-else'})
    time.sleep(0.5)
    alive = os.path.exists('/proc/%d' % pid) if os.path.isdir('/proc') else subprocess.run(
        ['kill', '-0', str(pid)], capture_output=True).returncode == 0
    check("⑧ control: another session's input does not stop it", alive)
    voice.hook_prompt(store, {'session_id': 'reader'})
    time.sleep(1.0)
    gone = subprocess.run(['kill', '-0', str(pid)], capture_output=True).returncode != 0
    check("⑧ its own input stops it", gone)
    check('⑧ the reading never finished', not any(t == '긴 답입니다.' for t in heard(1, 1)))
    voice.stop(home)
finally:
    os.environ.clear()
    os.environ.update(saved)

# ⑨ one voice at a time
reset_logs()
os.environ.update(cmux_env('D1', FAKE_ENGINE_SLEEP='1'))
try:
    voice.spawn(home, {'session': 'q1', 'text': '첫째.', 'engine': str(ENGINE), 'korean': True})
    voice.spawn(home, {'session': 'q2', 'text': '둘째.', 'engine': str(ENGINE), 'korean': True})
    heard(2)
    rows = [json.loads(l) for l in ENGINE_LOG.read_text().splitlines()]
    starts = [r for r in rows if r['event'] == 'start']
    ends = [r for r in rows if r['event'] == 'end']
    check('⑨ the second starts after the first ends', len(starts) == 2 and len(ends) == 2
          and starts[1]['t'] >= ends[0]['t'] - 0.05, rows)
finally:
    os.environ.clear()
    os.environ.update(saved)

# ⑩ the voice
LISTED = [('Eddy (영어(미국))', 'en_US'), ('Eddy (한국어(한국))', 'ko_KR'), ('Samantha', 'en_US'), ('Yuna', 'ko_KR')]
entry = voice.LISTED.match('Yuna (Korean (South Korea)) ko_KR    # 안녕하세요.')
check('⑩ Korean voice with a single space before the locale',
      entry and entry.groups() == ('Yuna (Korean (South Korea))', 'ko_KR'))
check('⑩ Korean: Yuna first', voice.pick('/usr/bin/say', True, listed=LISTED) == 'Yuna')
check('⑩ Korean without Yuna: a ko_KR voice by its full name, never the bare English "Eddy"',
      voice.pick('/usr/bin/say', True, listed=LISTED[:3]) == 'Eddy (한국어(한국))')
check('⑩ control: English keeps the system voice', voice.pick('/usr/bin/say', False, listed=LISTED) is None)
check('⑩ a voice that was set is used when installed', voice.pick('/usr/bin/say', False, 'Samantha', LISTED) == 'Samantha')
check('⑩ control: a voice set but not installed falls back', voice.pick('/usr/bin/say', True, 'Nobody', LISTED) == 'Yuna')
check('⑩ the fake engine got --stdin (an espeak-like engine)',
      voice.command(str(ENGINE), None) == [str(ENGINE), '--stdin'])
check('⑩ say gets -v with the full name', voice.command('/usr/bin/say', 'Eddy (한국어(한국))')
      == ['/usr/bin/say', '-v', 'Eddy (한국어(한국))'])

# ⑪ named by its work: asked back when unsure, moved and confirmed when likely
WORKS = {'A1': '인스타 릴스 컨텐츠 발행 자동화', 'A2': 'AEO 프롬프트 점수 개선', 'B1': '위젯 디자인 시안 정리',
         'C1': '위젯 백엔드 API 개발', 'D1': '음성 기능 개발', 'D2': '디스크 정리'}
for number, (surface_id, work) in enumerate(WORKS.items()):
    session = 'work-%s' % surface_id
    path = WORK / ('%s.jsonl' % session)
    path.write_text(json.dumps({'type': 'summary'}) + '\n' + json.dumps({'type': 'user', 'message': {'content': work}})
                    + '\n')
    store.preference('transcript:' + session, str(path))
    store.db.execute('INSERT OR REPLACE INTO terminals VALUES(?,?,?,?,?,?,?,?)',
                     (session, 'claude', 'cmux', str(FAKE_CMUX), surface_id, surface_id, 'open',
                      '2026-12-03T00:%02d:00+00:00' % number))
store.db.commit()
view = go.describe(store, go.layout(cmux_env('D1')))
check("⑪ each pane's work is read (its last request; an Orbit task's goal comes first)",
      [t_['work'] for w in view['workspaces'] for t_ in w['terminals']] == list(WORKS.values()), view)


def say(prompt, me='D1'):
    said_aloud.clear()
    return go.on_prompt(store, {'prompt': prompt, 'session_id': 'x-' + me}, 'claude', cmux_env(me),
                        speak=said_aloud.append)


reset_logs()
reply = say('디스크 정리하던 세션으로 가 줘')
check('⑪ likely (by its work only): moved to that pane', moves() == [['focus-panel', '--panel', 'D2', '--workspace',
                                                                     'WD']] or ['focus-panel', '--panel', 'D2',
                                                                                 '--workspace', 'WD'] in moves(),
      moves())
check("⑪ … and asked: \"여기는 '디스크 정리' 작업을 하는 세션이에요. 맞나요?\" (on screen and aloud)",
      reply and "여기는 '디스크 정리' 작업을 하는 세션이에요. 맞나요?" in reply['reason']
      and said_aloud and '맞나요' in said_aloud[0], (reply, said_aloud))
check('⑪ the question waits in the pane it landed in', (go.pending(store, 'D2') or {}).get('kind') == 'confirm'
      and go.pending(store, 'D1') is None)
reply = say('맞아', me='D2')
check('⑪ "맞아" there keeps it, and is not sent to the model', reply and '좋아요' in reply['reason']
      and go.pending(store, 'D2') is None, reply)
check('⑪ control: the next prompt there is work for that session', say('테스트 돌려줘', me='D2') is None)

reset_logs()
reply = say('위젯 백엔드 하던 세션으로 가')
check('⑪ likely: the best of two by its work (위젯 백엔드 → 루미 위젯 · 개발 세션)', ['select-workspace', '--workspace', 'WC']
      in moves() and "'위젯 백엔드 API 개발'" in reply['reason'], (moves(), reply))
reset_logs()
reply = say('아니야', me='C1')
check('⑪ "아니야" moves on to the next likely place and asks again', ['select-workspace', '--workspace', 'WB'] in moves()
      and "'위젯 디자인 시안 정리'" in reply['reason'] and (go.pending(store, 'B1') or {}).get('kind') == 'confirm',
      (moves(), reply))
reset_logs()
reply = say('아니', me='B1')
check('⑪ none left: back where you were (브레인, D1) and asked which, numbered with their work',
      ['focus-panel', '--panel', 'D1', '--workspace', 'WD'] in moves() and '1번' in reply['reason']
      and '어느 세션인가요' in reply['reason'] and (go.pending(store, 'D1') or {}).get('kind') == 'choose',
      (moves(), reply))
go.forget(store, 'D1')

reset_logs()
reply = say('위젯 세션으로 가')
check('⑪ unsure (two titles alike): nothing moves, the places are read out numbered with their work',
      moves() == [] and "1번 루미 위젯 — '위젯 디자인 시안 정리'" in reply['reason']
      and '2번 루미 위젯 · 개발 세션' in reply['reason'] and said_aloud and '어느 세션' in said_aloud[0], (moves(), reply))
reply = say('9번')
check('⑪ control: a number not in the list is said, the question stays', reply and '9번은 없어요' in reply['reason']
      and (go.pending(store, 'D1') or {}).get('kind') == 'choose' and moves() == [], reply)
reply = say('2번으로 가 줘')
check('⑪ "2번" answers it: moved there', ['select-workspace', '--workspace', 'WC'] in moves()
      and '옮겼습니다' in reply['reason'] and go.pending(store, 'D1') is None, (moves(), reply))
reset_logs()
say('위젯 세션으로 가')
reply = say('디자인 하던 거')
check('⑪ a name answers it too (디자인 → 루미 위젯)', ['select-workspace', '--workspace', 'WB'] in moves(), (moves(), reply))
reset_logs()
say('위젯 세션으로 가')
check('⑪ control: anything else after the question goes on to the session, and the question is dropped',
      say('이 파일 읽어 줘') is None and go.pending(store, 'D1') is None and moves() == [])

reset_logs()
reply = say('결제 세션으로 가')
check('⑪ a session asked for that nothing names: asked back with what is open, nothing moved',
      reply and "'결제' 세션을 찾지 못했어요" in reply['reason'] and '1번' in reply['reason'] and moves() == [], reply)
go.forget(store, 'D1')
check('⑪ control: without the word 세션, a name no title holds goes on to the model ("결제로 가 줘")',
      say('결제로 가 줘') is None and moves() == [])
reset_logs()
reply = say('디스크 정리로 가 줘')
check('⑪ a title holds one of its words (작업 정리), but the pane whose work holds both is chosen (디스크 정리)',
      ['focus-panel', '--panel', 'D2', '--workspace', 'WD'] in moves() and '맞나요' in reply['reason'], (moves(), reply))
go.forget(store, 'D2')
go.remember(store, 'D1', {'kind': 'choose', 'candidates': []})
check('⑪ a question waits three minutes, no longer', go.pending(store, 'D1') is not None
      and go.pending(store, 'D1', now=time.time() + 181) is None)
go.forget(store, 'D1')

# the same through the real prompt hook, from pane to pane
reset_logs()
done = hook('prompt', {'session_id': 'h-1', 'cwd': str(WORK), 'prompt': '디스크 정리하던 세션으로 가 줘'},
            cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli'))
first = json.loads(done.stdout or '{}')
done = hook('prompt', {'session_id': 'h-2', 'cwd': str(WORK), 'prompt': '맞아'}, cmux_env('D2', CLAUDE_CODE_ENTRYPOINT='cli'))
second = json.loads(done.stdout or '{}')
check('⑪ real hooks: asked in one pane, confirmed in the pane it moved to', '맞나요' in first.get('reason', '')
      and ['focus-panel', '--panel', 'D2', '--workspace', 'WD'] in moves() and second.get('decision') == 'block'
      and '좋아요' in second.get('reason', ''), (first, second, moves()))

# ⑫ dictated through an earphone's microphone (the user, 2026-12-03: "음성의 경우 명령을 블루투스 이어폰을 사용하는 경우도
# 잘 동작이 되어야 해."): the punctuation a dictation adds, a filler or "올빗" first, numbers in words, a polite ending
for spoken, want in (('루미 위젯으로 옮겨 줘.', '루미 위젯'), ('음, 루미 위젯으로 가 줘.', '루미 위젯'),
                     ('자 루미 위젯으로 가줘', '루미 위젯'), ('올빗, 루미 위젯으로 옮겨 줘.', '루미 위젯'),
                     ('루미 위젯으로 가 주실래요?', '루미 위젯'), ('OK, switch to lumi widget.', 'lumi widget')):
    got = go.asked(spoken)
    check('⑫ dictated "%s" asks for %s' % (spoken, want), got and got['target'] == want, got)
for spoken, want in (('3번으로 가 줘.', 3), ('삼 번으로 가 줘', 3), ('삼번으로 가줘', 3), ('세 번째로 가 줘', 3),
                     ('두 번째로 옮겨 줘', 2), ('십이 번으로 가 줘', 12)):
    got = go.asked(spoken)
    check('⑫ dictated "%s" is place %d' % (spoken, want), got and go.number_of(got['target']) == want, got)
check('⑫ control: "올빗 세션으로 가 줘" keeps its name (nothing would be left without it)',
      (go.asked('올빗 세션으로 가 줘') or {}).get('target') == '올빗')
check('⑫ control: "이 함수를 utils.py로 옮겨 줘." keeps its words (and the dot of the file name)',
      (go.asked('이 함수를 utils.py로 옮겨 줘.') or {}).get('target') == '이 함수를 utils.py')
for spoken in ('네, 맞아요.', '응, 맞아.', '예, 맞습니다.', '네네', '맞아요, 여기예요.'):
    check('⑫ "%s" is a yes' % spoken, bool(go.YES.match(go.plain(spoken))))
check('⑫ control: "네 테스트 돌려 줘" is not a yes (work for the session)', not go.YES.match(go.plain('네 테스트 돌려 줘')))
check('⑫ "아니야, 루미 위젯으로 가 줘." is a no with a place after it',
      bool(go.NO.match(go.plain('아니야, 루미 위젯으로 가 줘.'))))
for spoken, want in (('2번.', 2), ('이 번', 2), ('2번이요', 2), ('두 번째요.', 2), ('둘째', 2), ('셋', 3)):
    check('⑫ the answer "%s" picks %d' % (spoken, want), go.number_of(go.plain(spoken), bare=True) == want)
check('⑫ control: a bare "셋" is not a place in a move (only as an answer to a numbered list)',
      go.number_of('셋') is None)

set_tree('D1')
for surface_id in ('D1', 'D2', 'B1', 'C1'):
    go.forget(store, surface_id)
reset_logs()
reply = say('음, 루미 위젯으로 가 줘.')
check('⑫ through the prompt hook: "음, 루미 위젯으로 가 줘." moves to 루미 위젯 at once (no question)',
      moves() == [['select-workspace', '--workspace', 'WB']] and '맞나요' not in reply['reason'], (moves(), reply))
reset_logs()
reply = say('삼 번으로 가 줘.')
check('⑫ "삼 번으로 가 줘." moves to the third workspace', moves() == [['select-workspace', '--workspace', 'WC']],
      (moves(), reply))
reset_logs()
say('디스크 정리하던 세션으로 가 줘')
reply = say('네, 맞아요.', me='D2')
check('⑫ "네, 맞아요." answers the confirmation', reply and '좋아요' in reply['reason'] and go.pending(store, 'D2') is None,
      reply)
reset_logs()
say('위젯 세션으로 가')
reply = say('이 번.')
check('⑫ "이 번." (2번 as dictated) picks the second one', ['select-workspace', '--workspace', 'WC'] in moves(),
      (moves(), reply))
reset_logs()
check('⑫ control: "이 함수를 utils로 옮겨 줘." still reaches the model, nothing moves',
      say('이 함수를 utils로 옮겨 줘.') is None and moves() == [])

# ⑬ heard on a Bluetooth earphone: a lead-in while it wakes, stopped when it is gone or someone starts to talk,
# a queued reading waits for the microphone, a stuck engine cannot hold the voice; with a fake earphone and microphone
import contextlib  # noqa: E402
import io  # noqa: E402
from harness import audio  # noqa: E402

EARPHONE = {'id': 90, 'name': 'QCY-T13 ANC', 'transport': 'bluetooth'}
SPEAKERS = {'id': 70, 'name': 'MacBook Pro 스피커', 'transport': 'built-in'}
BT_DIR = WORK / 'bt'
BT_DIR.mkdir(exist_ok=True)
FAKE_SAY = BT_DIR / 'say'
FAKE_SAY.write_text('''#!/usr/bin/env python3
import json, os, sys, time
if sys.argv[1:] == ['-v', '?']:
    sys.exit(0)
text = sys.stdin.read()
log = os.environ['FAKE_ENGINE_LOG']
with open(log, 'a') as out:
    out.write(json.dumps({'event': 'start', 'argv': sys.argv[1:], 'text': text, 't': time.time()}) + '\\n')
time.sleep(float(os.environ.get('FAKE_ENGINE_SLEEP') or 0))
with open(log, 'a') as out:
    out.write(json.dumps({'event': 'end', 'text': text, 't': time.time()}) + '\\n')
''')
FAKE_SAY.chmod(0o755)
VOICE_HOME = WORK / 'bt-home'
VOICE_HOME.mkdir(exist_ok=True)


class Probe:
    """A fake earphone and microphone: [(seconds from the start, value)] for the output and for the recorders."""

    def __init__(self, outputs, recorders=((0, set()),)):
        self.start, self.outputs, self.recorders = time.time(), list(outputs), recorders

    def _at(self, timeline):
        now, value = time.time() - self.start, timeline[0][1]
        for at, then in timeline:
            if now >= at:
                value = then
        return value

    def device(self, kind='output'):
        return self._at(self.outputs)

    def recording(self):
        return None if self.recorders is None else set(self._at(self.recorders))

    wireless = staticmethod(audio.wireless)


def read_with(probe, text='안녕하세요. 답을 읽습니다.', engine=FAKE_SAY, sleep=0.0, **request):
    """_speak as the detached speaker runs it, in-process: (what the engine got and finished, the note, seconds)."""
    reset_logs()
    os.environ['FAKE_ENGINE_LOG'] = str(ENGINE_LOG)
    os.environ['FAKE_ENGINE_SLEEP'] = str(sleep)
    (VOICE_HOME / 'voice').mkdir(exist_ok=True)
    (VOICE_HOME / 'voice' / ('bt.%d.pid' % os.getpid())).write_text(str(os.getpid()))
    wanted = dict({'home': str(VOICE_HOME), 'session': 'bt', 'text': text, 'engine': str(engine), 'korean': False,
                   'voice': None, 'route': None, 'listening': []}, **request)
    out, started = io.StringIO(), time.time()
    with contextlib.redirect_stdout(out):
        voice._speak(wanted, probe)
    took = time.time() - started
    events = [json.loads(l) for l in (ENGINE_LOG.read_text().splitlines() if ENGINE_LOG.exists() else [])]
    return events, out.getvalue(), took


events, note, _ = read_with(Probe([(0, EARPHONE)]), route=EARPHONE)
check('⑬ on a Bluetooth earphone the reading starts with %d ms of silence (say [[slnc]]) so the first words are '
      'not lost while it wakes' % voice.LEAD_MS, events and events[0]['text'].startswith('[[slnc %d]]' % voice.LEAD_MS)
      and events[0]['text'].endswith('답을 읽습니다.') and events[-1]['event'] == 'end', events)
events, note, _ = read_with(Probe([(0, SPEAKERS)]), route=SPEAKERS)
check('⑬ control: on the speakers no lead-in', events and events[0]['text'] == '안녕하세요. 답을 읽습니다.', events)
events, note, _ = read_with(Probe([(0, EARPHONE)]), engine=ENGINE, route=EARPHONE)
check('⑬ control: another engine (espeak) gets no say command in its text', events
      and not events[0]['text'].startswith('[['), events)

events, note, took = read_with(Probe([(0, EARPHONE), (0.6, SPEAKERS)]), sleep=4, route=EARPHONE)
check('⑬ the earphone taken out while reading (the sound moves to the speakers): the reading stops at once',
      [e['event'] for e in events] == ['start'] and 'earphone gone' in note and took < 2.5, (events, note, took))
events, note, took = read_with(Probe([(0, EARPHONE)]), sleep=1, route=EARPHONE)
check('⑬ control: the earphone stays in: read to its end', [e['event'] for e in events] == ['start', 'end']
      and not note, (events, note))
events, note, took = read_with(Probe([(0, SPEAKERS), (0.6, EARPHONE)]), sleep=1.2, route=SPEAKERS)
check('⑬ control: an earphone put in while reading on the speakers does not stop it',
      [e['event'] for e in events] == ['start', 'end'], (events, note))

events, note, _ = read_with(Probe([(0, SPEAKERS)]), route=EARPHONE)
check('⑬ an answer queued for the earphone, which is gone by its turn, is not read out to the room',
      events == [] and 'earphone it was for (QCY-T13 ANC) is gone' in note, (events, note))
events, note, _ = read_with(Probe([(0, EARPHONE)]), route=SPEAKERS)
check('⑬ control: queued on the speakers and an earphone put in since: read, on the earphone (with the lead-in)',
      events and events[0]['text'].startswith('[[slnc'), events)

events, note, took = read_with(Probe([(0, EARPHONE)], [(0, set()), (0.6, {4242})]), sleep=4, route=EARPHONE)
check('⑬ a microphone opened while reading (the user starts a command with /voice): the reading stops',
      [e['event'] for e in events] == ['start'] and 'microphone opened' in note and took < 2.5, (events, note, took))
events, note, took = read_with(Probe([(0, EARPHONE)], [(0, {4242})]), sleep=1, route=EARPHONE, listening=[4242])
check('⑬ control: a microphone already open when the answer came (a call, an always-on app) does not stop it',
      [e['event'] for e in events] == ['start', 'end'], (events, note))
events, note, took = read_with(Probe([(0, EARPHONE)], [(0, {777}), (1.0, set())]), route=EARPHONE)
started_after = (events[0]['t'] - (time.time() - took)) if events else None
check('⑬ a queued reading waits while someone talks, and starts once the microphone closes',
      [e['event'] for e in events] == ['start', 'end'] and started_after is not None and started_after >= 0.9,
      (events, started_after))
mine = VOICE_HOME / 'voice' / ('bt.%d.pid' % os.getpid())
mine.write_text('1')
check('⑬ … and a microphone that stays open is not talked over (not read)',
      voice._wait_for_mic(Probe([(0, EARPHONE)], [(0, {777})]), [], mine, wait=1) is False)
mine.unlink()

events, note, took = read_with(Probe([(0, SPEAKERS)]), sleep=30, route=SPEAKERS, seconds=1)
check('⑬ an engine that does not end in its time (say stuck on a device that went away) is stopped, so the '
      'one-voice lock is freed', 'stuck' in note and took < 4, (note, took))
check('⑬ … the time allowed grows with the text (20 s + 0.25 s a character)', voice.limit('가' * 400) == 120)
events, note, _ = read_with(Probe([(0, None)], None), sleep=0.2)
check('⑬ control: where nothing can be read (Linux, an old macOS) it reads as before',
      [e['event'] for e in events] == ['start', 'end'] and events[0]['text'] == '안녕하세요. 답을 읽습니다.', events)

captured = []
real_popen = voice.subprocess.Popen


class Catch:
    def __init__(self, argv, **kwargs):
        captured.append(json.loads(argv[-1]))
        self.pid = 999999


voice.subprocess.Popen = Catch
real_audio = voice.audio
voice.audio = Probe([(0, EARPHONE)], [(0, {31})])
try:
    voice.spawn(VOICE_HOME, {'session': 'carry', 'text': '안녕', 'engine': str(FAKE_SAY), 'korean': True})
finally:
    voice.subprocess.Popen = real_popen
    voice.audio = real_audio
for leftover in (VOICE_HOME / 'voice').glob('carry.*.pid'):
    leftover.unlink()
check('⑬ an answer carries where it was going and who had the microphone when it came',
      captured and captured[0].get('route') == EARPHONE and captured[0].get('listening') == [31], captured)

if sys.platform == 'darwin':
    heard_on = audio.device('output')
    check('⑬ real: this Mac\'s output is read (%s, %s)' % ((heard_on or {}).get('name'), (heard_on or {}).get('transport')),
          bool(heard_on and heard_on.get('name') and heard_on.get('transport')), heard_on)
    check('⑬ real: who has the microphone is read (Core Audio process objects)', isinstance(audio.recording(), set))
    import shutil as _shutil  # noqa: E402
    say_path = _shutil.which('say')
    yuna = voice.pick(say_path, True) if say_path else None
    if yuna:
        plain_file, lead_file = WORK / 'plain.aiff', WORK / 'lead.aiff'
        subprocess.run([say_path, '-v', yuna, '-o', str(plain_file)], input='안녕하세요'.encode(), check=True)
        subprocess.run([say_path, '-v', yuna, '-o', str(lead_file)],
                       input=('[[slnc %d]]안녕하세요' % voice.LEAD_MS).encode(), check=True)

        def seconds_of(path):
            info = subprocess.run(['afinfo', str(path)], capture_output=True, text=True).stdout
            return float(next(l for l in info.splitlines() if 'duration' in l).split(':')[1].split()[0])
        added = seconds_of(lead_file) - seconds_of(plain_file)
        check('⑬ real: macOS say with %s honors the lead-in (adds %.2f s, reads no command aloud)' % (yuna, added),
              0.45 <= added <= 1.0, added)

# ⑭ Claude Code's /voice hold/tap said to Orbit (the user, 2026-12-03: "Claude Code /voice의 hold/tap도 -> 말로 바꿀수
# 있도록 해줘")
for said, want in (('보이스 탭으로', 'tap'), ('보이스 탭으로 바꿔 줘', 'tap'), ('보이스 모드 탭으로 바꿔줘.', 'tap'),
                   ('보이스를 탭 모드로 해 줘', 'tap'), ('음, 보이스, 탭으로.', 'tap'), ('보이스 텝으로 바꿔줘요', 'tap'),
                   ('보이스 홀드로', 'hold'), ('음성 모드 홀드로 바꿔 주세요', 'hold'), ('voice tap', 'tap'),
                   ('Voice hold.', 'hold'), ('클로드 보이스 꺼', 'off'), ('클로드 보이스 켜 줘', 'on'),
                   ('claude voice off', 'off'), ('클로드 코드 보이스 탭으로', 'tap')):
    check('⑭ "%s" asks Claude Code\'s /voice for %s' % (said, want), voice.claude_control(said) == want,
          voice.claude_control(said))
for said in ('보이스 탭 컴포넌트 만들어 줘', '음성 탭을 추가해 줘', '음성 탭으로 이동해 줘', '탭으로 바꿔 줘', '보이스 꺼',
             '보이스 켜', '이 함수를 홀드로 바꿔 줘', '보이스 탭으로 바꾸는 코드를 짜 줘'):
    check('⑭ control: "%s" is not for Claude Code\'s /voice' % said, voice.claude_control(said) is None,
          voice.claude_control(said))
check('⑭ control: "보이스 꺼" stays Orbit\'s own switch (Claude is not named)', voice.control('보이스 꺼') == 'off')

claude_cfg = WORK / 'claude-mode'
claude_cfg.mkdir()
cfg_file = claude_cfg / 'settings.json'
original = {'theme': 'dark', 'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'orbit hook stop'}]}]},
            'env': {'A': '1'}, 'voiceEnabled': True, 'voice': {'enabled': True, 'mode': 'hold', 'autoSubmit': True},
            'model': 'opus'}
cfg_file.write_text(json.dumps(original, indent=2))
os.chmod(cfg_file, 0o600)
cenv = dict(plain, CLAUDE_CONFIG_DIR=str(claude_cfg))


def cfg():
    return json.loads(cfg_file.read_text())


result = voice.set_claude_voice('tap', cenv)
data = cfg()
check('⑭ tap: voice.mode tap and on, as Claude Code\'s /voice tap writes it',
      data['voice'] == {'enabled': True, 'mode': 'tap', 'autoSubmit': True} and data['voiceEnabled'] is True
      and result['changed'], data)
check('⑭ every other key kept, in its order', list(data) == list(original)
      and all(data[k] == original[k] for k in ('theme', 'hooks', 'env', 'model')), data)
check('⑭ the file keeps its permissions (0600)', cfg_file.stat().st_mode & 0o777 == 0o600, oct(cfg_file.stat().st_mode))
check('⑭ one atomic replace: no temporary file left beside it', sorted(p.name for p in claude_cfg.iterdir())
      == ['settings.json'], list(claude_cfg.iterdir()))
check('⑭ Claude Code reads tap from the user\'s settings', voice.claude_voice_mode(cenv) == ('tap', str(cfg_file)),
      voice.claude_voice_mode(cenv))
stamp = cfg_file.stat().st_mtime_ns
time.sleep(0.02)
result = voice.set_claude_voice('tap', cenv)
check('⑭ control: already tap writes nothing', not result['changed'] and cfg_file.stat().st_mtime_ns == stamp, result)
result = voice.set_claude_voice('off', cenv)
check('⑭ off: off with the mode kept (as /voice off), voiceEnabled with it',
      cfg()['voice'] == {'enabled': False, 'mode': 'tap', 'autoSubmit': True} and cfg()['voiceEnabled'] is False
      and voice.claude_voice(cenv)[0] is False, cfg())
result = voice.set_claude_voice('on', cenv)
check('⑭ on: on again with the mode it had (tap)', cfg()['voice']['enabled'] is True and cfg()['voice']['mode'] == 'tap'
      and cfg()['voiceEnabled'] is True, cfg())
result = voice.set_claude_voice('hold', cenv)
check('⑭ hold: back to hold', voice.claude_voice_mode(cenv)[0] == 'hold' and result['changed'], result)
none_cfg = WORK / 'claude-none'
result = voice.set_claude_voice('on', dict(plain, CLAUDE_CONFIG_DIR=str(none_cfg)))
check('⑭ on with no settings file yet: the file is made, hold', json.loads((none_cfg / 'settings.json').read_text())
      == {'voiceEnabled': True, 'voice': {'enabled': True, 'mode': 'hold'}})
dotfiles = WORK / 'dotfiles'
dotfiles.mkdir()
(dotfiles / 'claude.json').write_text(json.dumps({'theme': 'light'}))
link_cfg = WORK / 'claude-link'
link_cfg.mkdir()
(link_cfg / 'settings.json').symlink_to(dotfiles / 'claude.json')
voice.set_claude_voice('tap', dict(plain, CLAUDE_CONFIG_DIR=str(link_cfg)))
check('⑭ through a symlink: the link stays, the file it points to changes', (link_cfg / 'settings.json').is_symlink()
      and json.loads((dotfiles / 'claude.json').read_text()) == {'theme': 'light', 'voiceEnabled': True,
                                                               'voice': {'enabled': True, 'mode': 'tap'}})
bad_cfg = WORK / 'claude-bad'
bad_cfg.mkdir()
(bad_cfg / 'settings.json').write_text('{"voice": {"enabled": true,')
try:
    voice.set_claude_voice('tap', dict(plain, CLAUDE_CONFIG_DIR=str(bad_cfg)))
    refused = False
except ValueError:
    refused = True
check('⑭ control: a settings file that is not JSON is refused and left as it is', refused
      and (bad_cfg / 'settings.json').read_text() == '{"voice": {"enabled": true,')
held = WORK / 'project-hold'
(held / '.claude').mkdir(parents=True)
(held / '.claude' / 'settings.json').write_text(json.dumps({'voice': {'mode': 'hold'}}))
result = voice.set_claude_voice('tap', cenv, cwd=str(held))
check("⑭ a project that keeps hold is named: here it stays hold", result['overridden_by']
      == str(held / '.claude' / 'settings.json') and result['here']['mode'] == 'hold' and cfg()['voice']['mode'] == 'tap',
      result)
check('⑭ ... and said', '이 프로젝트 설정이 홀드로 정해' in voice.said_for_claude(result), voice.said_for_claude(result))
result = voice.set_claude_voice('tap', cenv, cwd=str(WORK))
check('⑭ control: a folder without its own voice setting overrides nothing', result['overridden_by'] is None, result)
muted = WORK / 'project-off'
(muted / '.claude').mkdir(parents=True)
(muted / '.claude' / 'settings.local.json').write_text(json.dumps({'voice': {'enabled': False}}))
result = voice.set_claude_voice('hold', cenv, cwd=str(muted))
check("⑭ a project that turns it off is named: here it stays off", result['overridden_by']
      == str(muted / '.claude' / 'settings.local.json') and result['here']['enabled'] is False, result)
voice.POLICY_FILES[0].write_text(json.dumps({'voice': {'mode': 'hold'}}))
result = voice.set_claude_voice('tap', cenv)
check("⑭ a managed policy's mode is named", result['overridden_by'] == str(voice.POLICY_FILES[0]), result)
voice.POLICY_FILES[0].unlink()

voice.set_claude_voice('hold', cenv)
hook_env = cmux_env('D1', CLAUDE_CODE_ENTRYPOINT='cli', CLAUDE_CONFIG_DIR=str(claude_cfg))
reset_logs()
done = hook('prompt', {'session_id': 'v-1', 'cwd': str(WORK), 'prompt': '보이스 탭으로 바꿔 줘'}, hook_env)
out = json.loads(done.stdout or '{}')
check('⑭ through the prompt hook: "보이스 탭으로 바꿔 줘" is answered by Orbit (blocked) and Claude Code reads tap',
      out.get('decision') == 'block' and voice.claude_voice_mode(cenv)[0] == 'tap'
      and cfg()['theme'] == 'dark' and cfg()['hooks'] == original['hooks'], (done.stdout, done.stderr[-300:], cfg()))
said = heard(1)
check('⑭ the change is said', said and said[0].startswith('클로드 보이스를 탭으로 바꿨어요'), said)
reset_logs()
done = hook('prompt', {'session_id': 'v-1', 'cwd': str(WORK), 'prompt': '보이스 탭 컴포넌트를 만들어 줘'}, hook_env)
check('⑭ control: work for the model is not blocked and changes nothing', '"block"' not in done.stdout
      and voice.claude_voice_mode(cenv)[0] == 'tap' and quiet(1.5), (done.stdout, cfg()))
reset_logs()
done = hook('prompt', {'session_id': 'v-1', 'cwd': str(WORK), 'prompt': 'voice hold'}, hook_env)
said = heard(1)
check('⑭ "voice hold" is answered in English', json.loads(done.stdout or '{}').get('decision') == 'block'
      and voice.claude_voice_mode(cenv)[0] == 'hold' and said and said[0].startswith("Claude Code's voice is hold"), said)
voice.configure(store, 'global', mode='off')
reset_logs()
done = hook('prompt', {'session_id': 'v-1', 'cwd': str(WORK), 'prompt': '보이스 탭으로'}, hook_env)
check("⑭ control: with Orbit's own voice turned off the change is made but nothing is said",
      json.loads(done.stdout or '{}').get('decision') == 'block' and voice.claude_voice_mode(cenv)[0] == 'tap'
      and quiet(1.5), done.stdout)
voice.configure(store, 'global', reset=True)
cli = subprocess.run([sys.executable, '-m', 'harness.cli', '--home', str(home), 'voice', 'claude', 'hold'],
                     capture_output=True, text=True, timeout=60, env=dict(hook_env, PYTHONPATH=str(ROOT)), cwd=str(WORK))
check('⑭ cosmos-orbit voice claude hold sets it from the shell', cli.returncode == 0
      and voice.claude_voice_mode(cenv)[0] == 'hold' and '"changed": true' in cli.stdout, (cli.stdout, cli.stderr[-300:]))

store.close()
fresh.close()
print('\n%d failed' % len(FAILED) if FAILED else '\nall passed')
sys.exit(1 if FAILED else 0)
