#!/usr/bin/env python3
"""A voice conversation is not talked over (voice.py, codex_voice.py, audio.py). Model-free, with a fake Codex home, a
fake speech engine and a fake microphone: nothing is said aloud and the user's own Codex is never read.

The user, 2026-12-21: "챗GPT 쪽 계열에서는 라이브 대화를 계속 실시간으로 이어서 하는데 그때마다 올빗이 … 완료되는 줄 알고 그거에
대해서 이제 서머리를 이제 대화로 나한테 전달을 하려고 하거든", "끝점을 사실상 알 수 없는 구조잖아", "요거를 그냥 풀어줄 수만 있으면".

① a transcript holds an open conversation when its last realtime session line is a start (the lines as the ChatGPT
   desktop app's Codex 159 writes them, read 2026-12-21); controls: closed, closed then opened again (open), none (a
   typed session), a missing file, no path, a broken line, a transcript segment whose words name the marker
② going on now: open and written within FRESH, under CODEX_HOME/sessions/Y/M/D, also as the speaker's probe reads it
   (audio.conversations); controls: open but not written for longer (an app that quit without closing it), closed,
   typed
③ through the real Stop hook (cosmos-orbit hook stop --host codex): a turn that ends inside an open conversation says
   nothing, one that ends with a question too; controls: the same session after it closed, a typed Codex desktop
   session, a Claude Code session — each heard
④ through the real Stop hook and the real detached speaker: a Claude Code session that finishes while a conversation
   goes on is not read over it and is read once it closes; control: with none going on it is read at once
⑤ the speaker in-process (a fake probe that can tell): a reading waits a conversation out however long it runs, past
   WAIT_FOR_MIC too, and is read after it (the user, 2026-12-21: "대화가 끝날 때까지 기다리는 게 좋을 것 같아"); stopped
   while it waits, it leaves at once and says why; controls: none going on and a probe that cannot tell read at once
"""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
for name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_VOICE', 'ORBIT_VOICE_ENGINE', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID',
             'TMUX', 'TMUX_PANE', 'CMUX_SURFACE_ID', 'CMUX_PANEL_ID', 'CMUX_WORKSPACE_ID', 'CMUX_BUNDLED_CLI_PATH',
             'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CONFIG_DIR', 'CLAUDE_PROJECT_DIR'):
    os.environ.pop(name, None)
WORK = Path(tempfile.mkdtemp(prefix='orbit-conversation-'))
CODEX_HOME = WORK / 'codex'
os.environ['CODEX_HOME'] = str(CODEX_HOME)                  # never the user's own ~/.codex
os.environ['CLAUDE_CONFIG_DIR'] = str(WORK / 'claude')

from harness import audio, codex_voice, voice  # noqa: E402

FAILED = []


def check(label, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + label + ('' if ok else '  ' + str(detail)[:400]))
    if not ok:
        FAILED.append(label)


META = {'timestamp': '2026-12-21T07:57:02.000Z', 'type': 'session_meta',
        'payload': {'originator': 'Codex Desktop', 'source': 'vscode', 'cwd': str(WORK)}}
KINDS = {'opened': codex_voice.OPENED, 'closed': codex_voice.CLOSED, 'segment': 'transcript_segment'}


def item(kind, **more):
    if kind in KINDS:
        return {'timestamp': '2026-12-21T09:15:18.649Z', 'type': 'realtime_item',
                'payload': dict({'id': 'rt-item', 'realtime_session_id': 'rt-1', 'type': KINDS[kind]}, **more)}
    return {'timestamp': '2026-12-21T09:15:19.000Z', 'type': 'event_msg', 'payload': {'type': kind}}


def transcript(path, *kinds):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [META] + [item(k) if isinstance(k, str) else k for k in kinds]
    path.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows))
    return path


def add(path, *kinds):
    with open(path, 'a') as out:
        for k in kinds:
            out.write(json.dumps(item(k) if isinstance(k, str) else k) + '\n')


# ① open, as the last realtime session line says
OPEN = ('opened', 'segment', 'task_started', 'segment', 'task_complete', 'segment', 'task_started')
check('① a conversation that began and has not closed is open',
      codex_voice.conversing(transcript(WORK / 'open.jsonl', *OPEN)) is True)
check('① control: one that closed is not',
      codex_voice.conversing(transcript(WORK / 'closed.jsonl', *(OPEN + ('task_complete', 'closed')))) is False)
check('① one closed, then another begun: open',
      codex_voice.conversing(transcript(WORK / 'again.jsonl', 'opened', 'segment', 'closed', 'task_started',
                                        'task_complete', 'opened', 'segment')) is True)
check('① control: a typed session (no realtime line) is not',
      codex_voice.conversing(transcript(WORK / 'typed.jsonl', 'task_started', 'task_complete')) is False)
check('① control: a missing file and no path are not', codex_voice.conversing(WORK / 'none.jsonl') is False
      and codex_voice.conversing(None) is False and codex_voice.conversing('') is False)
broken = transcript(WORK / 'broken.jsonl', *OPEN)
with open(broken, 'a') as out:
    out.write('{"type": "realtime_item", "payload": {"type": "realtime_session_closed"')   # cut while it was written
check('① a line cut while it was written is skipped, not read as a close', codex_voice.conversing(broken) is True)
check('① control: words that name the marker in what was said are not a marker',
      codex_voice.conversing(transcript(WORK / 'words.jsonl', 'opened', 'closed',
                                        item('segment', text=codex_voice.OPENED, role='user'))) is False)

# ② going on now
DAY = codex_voice.sessions() / '2026' / '12' / '21'
check('② the sessions folder is CODEX_HOME/sessions', codex_voice.sessions() == CODEX_HOME / 'sessions'
      and codex_voice.sessions({}) == Path('~/.codex/sessions').expanduser())
check('② control: no Codex home at all: none', codex_voice.conversations() == [] and audio.conversations() == [])
live = transcript(DAY / 'rollout-2026-12-21T16-57-02-live.jsonl', *OPEN)
stale = transcript(DAY / 'rollout-2026-12-21T09-00-00-stale.jsonl', *OPEN)
old = time.time() - 2 * codex_voice.FRESH
os.utime(stale, (old, old))
transcript(DAY / 'rollout-2026-12-21T10-00-00-closed.jsonl', *(OPEN + ('closed',)))
transcript(DAY / 'rollout-2026-12-21T11-00-00-typed.jsonl', 'task_started', 'task_complete')
check('② the one open and written lately is going on; controls: open but untouched for longer than FRESH (an app '
      'that quit without closing it), closed, typed', codex_voice.conversations() == [str(live)],
      codex_voice.conversations())
check("② the speaker's probe reads the same (audio.conversations)", audio.conversations() == [str(live)])
add(live, 'task_complete', 'closed')
check('② closed: none going on', codex_voice.conversations() == [])
for path in DAY.glob('*.jsonl'):
    path.unlink()

# ③ through the real Stop hook
ENGINE = WORK / 'speak'
ENGINE.write_text('''#!/usr/bin/env python3
import json, os, sys, time
text = sys.stdin.read()
log = os.environ['FAKE_ENGINE_LOG']
with open(log, 'a') as out:
    out.write(json.dumps({'event': 'start', 'text': text, 't': time.time()}) + '\\n')
time.sleep(float(os.environ.get('FAKE_ENGINE_SLEEP') or 0))
with open(log, 'a') as out:
    out.write(json.dumps({'event': 'end', 'text': text, 't': time.time()}) + '\\n')
''')
ENGINE.chmod(0o755)
ENGINE_LOG = WORK / 'engine.log'
HOME = WORK / 'home'
ENV = dict(os.environ, ORBIT_VOICE='on', ORBIT_VOICE_ENGINE=str(ENGINE), FAKE_ENGINE_LOG=str(ENGINE_LOG),
           CLAUDE_CODE_ENTRYPOINT='cli', PYTHONPATH=str(ROOT))
ANSWER = '피드 화면을 고쳤어요. 테스트도 모두 통과했어요.'


def hook(payload, host='codex'):
    return subprocess.run([sys.executable, '-m', 'harness.cli', '--home', str(HOME), 'hook', 'stop', '--host', host],
                          input=json.dumps(payload), capture_output=True, text=True, timeout=60, env=ENV,
                          cwd=str(WORK))


def ends():
    rows = [json.loads(l) for l in (ENGINE_LOG.read_text().splitlines() if ENGINE_LOG.exists() else [])]
    return [r for r in rows if r['event'] == 'end']


def heard(count=1, wait=10.0):
    deadline = time.time() + wait
    while time.time() < deadline and len(ends()) < count:
        time.sleep(0.1)
    return [r['text'] for r in ends()]


def quiet(wait=2.5):
    time.sleep(wait)
    return not ENGINE_LOG.exists() or not ENGINE_LOG.read_text().strip()


def reset():
    if ENGINE_LOG.exists():
        ENGINE_LOG.unlink()


talk = transcript(WORK / 'desktop-voice.jsonl', *OPEN)
base = {'session_id': 'rt-1', 'cwd': str(WORK), 'stop_hook_active': False, 'last_assistant_message': ANSWER,
        'transcript_path': str(talk), 'hook_event_name': 'Stop'}
reset()
result = hook(base)
check('③ a Codex turn that ends inside an open voice conversation says nothing (its own voice says the answer)',
      result.returncode == 0 and quiet(), (result.returncode, result.stderr[-300:], heard(1, 0)))
reset()
hook(dict(base, last_assistant_message='고쳤어요. 이대로 머지할까요?'))
check('③ one that ends with a question says nothing either', quiet(), heard(1, 0))
add(talk, 'task_complete', 'closed')
reset()
hook(base)
check('③ control: the same session once the conversation closed is heard as before',
      heard(1) == ['끝났어요. 피드 화면을 고쳤어요.'], heard(1, 0))
reset()
hook(dict(base, session_id='typed-1', transcript_path=str(transcript(WORK / 'desktop-typed.jsonl', 'task_started',
                                                                        'task_complete'))))
check('③ control: a typed Codex desktop session is heard', heard(1) == ['끝났어요. 피드 화면을 고쳤어요.'], heard(1, 0))
reset()
hook(dict(base, session_id='claude-1', transcript_path=str(transcript(WORK / 'claude-open.jsonl', *OPEN))), 'claude')
check('③ control: a Claude Code session is heard (only a Codex transcript holds a conversation)',
      heard(1) == ['끝났어요. 피드 화면을 고쳤어요.'], heard(1, 0))

# ④ the real speaker while a conversation goes on elsewhere
going = transcript(DAY / 'rollout-2026-12-21T16-57-02-going.jsonl', *OPEN)
reset()
hook(dict(base, session_id='claude-2', transcript_path=''), 'claude')
check('④ a Claude Code session finishing while a ChatGPT/Codex voice conversation goes on is not read over it',
      quiet(3.0), heard(1, 0))
closed_at = time.time()
add(going, 'task_complete', 'closed')
got = heard(1, 10.0)
first = [json.loads(l) for l in ENGINE_LOG.read_text().splitlines()][0] if ENGINE_LOG.exists() else {}
check('④ it is read once the conversation closes', got == ['끝났어요. 피드 화면을 고쳤어요.']
      and first.get('t', 0) >= closed_at, (got, first.get('t', 0) - closed_at))
reset()
started = time.time()
hook(dict(base, session_id='claude-3', transcript_path=''), 'claude')
got = heard(1, 10.0)
first = [json.loads(l) for l in ENGINE_LOG.read_text().splitlines()][0] if ENGINE_LOG.exists() else {}
check('④ control: with none going on it is read at once', got == ['끝났어요. 피드 화면을 고쳤어요.']
      and first.get('t', 99e9) - started < 3.0, (got, first.get('t', 0) - started))

# ⑤ the speaker in-process
VOICE_HOME = WORK / 'speaker-home'


class Probe:
    """Speakers, no microphone, and a conversation going on as told: [(seconds from the start, True or False)]."""

    def __init__(self, going=((0, False),)):
        self.start, self.going = time.time(), list(going)

    def device(self, kind='output'):
        return {'id': 70, 'name': 'MacBook Pro 스피커', 'transport': 'built-in'}

    def recording(self):
        return set()

    def conversations(self):
        now, value = time.time() - self.start, self.going[0][1]
        for at, then in self.going:
            if now >= at:
                value = then
        return ['rollout.jsonl'] if value else []

    wireless = staticmethod(audio.wireless)


class Blind(Probe):
    conversations = None                                    # a probe that cannot tell


def read_with(probe, stop_after=None):
    reset()
    os.environ['FAKE_ENGINE_LOG'] = str(ENGINE_LOG)
    mine = VOICE_HOME / 'voice' / ('cv.%d.pid' % os.getpid())
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_text(str(os.getpid()))
    if stop_after is not None:
        threading.Timer(stop_after, lambda: mine.unlink()).start()
    request = {'home': str(VOICE_HOME), 'session': 'cv', 'text': '안녕하세요. 답을 읽습니다.', 'engine': str(ENGINE),
               'korean': False, 'voice': None, 'route': None, 'listening': []}
    out, began = io.StringIO(), time.time()
    with contextlib.redirect_stdout(out):
        voice._speak(request, probe)
    took = time.time() - began
    rows = [json.loads(l) for l in (ENGINE_LOG.read_text().splitlines() if ENGINE_LOG.exists() else [])]
    return rows, out.getvalue(), took, began


rows, note, took, began = read_with(Probe([(0, True), (1.5, False)]))
check('⑤ a queued reading waits while a conversation goes on and starts after it closes',
      [r['event'] for r in rows] == ['start', 'end'] and rows[0]['t'] - began >= 1.4, (rows, note, took))
voice.WAIT_FOR_MIC, saved = 1, voice.WAIT_FOR_MIC
rows, note, took, began = read_with(Probe([(0, True), (3.0, False)]))
check('⑤ a conversation longer than WAIT_FOR_MIC is waited out: read after it ends, not dropped',
      [r['event'] for r in rows] == ['start', 'end'] and rows[0]['t'] - began >= 2.9, (rows, note, took))
voice.WAIT_FOR_MIC = saved
rows, note, took, _ = read_with(Probe([(0, True)]), stop_after=1.0)
check('⑤ stopped while it waits (new input, voice stop): it leaves at once, nothing read, and the note says why',
      rows == [] and 'voice conversation' in note and took < 3.5, (rows, note, took))
rows, note, took, began = read_with(Probe())
check('⑤ control: none going on: read at once', [r['event'] for r in rows] == ['start', 'end']
      and rows[0]['t'] - began < 1.0 and not note, (rows, note, took))
rows, note, took, began = read_with(Blind())
check('⑤ control: a probe that cannot tell reads at once', [r['event'] for r in rows] == ['start', 'end']
      and rows[0]['t'] - began < 1.0, (rows, note, took))

print('%d failed' % len(FAILED) if FAILED else 'ALL PASS')
sys.exit(1 if FAILED else 0)
