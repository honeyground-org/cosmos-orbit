#!/usr/bin/env python3
"""Orbit's own listening (listen.py) and the shortcut that calls it (hotkey.py). Model-free, microphone-free: a fake
sound source (levels made of numbers), a fake engine, a fake cmux (its tree, each pane's screen, the keys typed) and
controls; no real pane is typed into and nothing is said aloud. ORBIT_LISTEN_REAL=1 adds the real shortcut: a login
item style process registers ctrl+option+cmd+F19, System Events presses it, and the listening it starts is seen.

① when a listening ends: listen — the words, then QUIET_END of quiet; words from the first moment still heard; nothing
   heard in START_WAIT; hold — the release, and a tap shorter than HOLD_TAP listens on as listen does; the cap
② the shortcut's press and release (Trigger): hold starts on the press and stops on the release; listen starts on the
   press, the release does nothing, a second press while it records stops it; a press after it ended starts a new
   one; the stop is the file the listening reads (stop_file), and a listening started by the CLI stops on it; auto
   (built in): a tap listens once, held listens while held, two taps start the conversation (the tap's listening
   cancelled, nothing sent), a press ends what listens; controls: two taps far apart, a repeat while held; the stop
   file's word decides (tap / let go / cancel), timed on the keys, not by the seconds recorded
③ what was heard, done: a move moves (nothing typed); "올빗 듣기 홀드로" sets hold for every session (nothing typed);
   "코덱스 멈춰" goes to codex_voice; anything else is typed into the keyboard's pane and sent when it runs Claude Code
   or Codex; controls: a shell pane is not typed into (the words go to the clipboard), a draft refuses the keys
   (clipboard), no cmux (clipboard)
④ nothing heard is not written down at all (the engine is not called); what Whisper writes for a short noise
   ("시청해 주셔서 감사합니다") is dropped; no engine chosen: said, nothing recorded
⑤ how the listening ends, said: listen_control phrases; controls: "듣기 평가 문제 만들어 줘", "보이스 홀드로" (Claude's)
⑥ the shortcut's keys: option+space built in (two keys), ctrl+shift+space and the like; controls: a bare letter or
   space, an unknown key; keys another app holds are noted and said
⑦ through the real prompt hook: "올빗 듣기 홀드로" is answered by Orbit (blocked) and set; control: work goes on
⑭ off means off: the model gone from this Mac is said (install it again), once in a conversation, which ends; the
   shortcut turned off ends the conversation it started (cancelled); removing the listening engine in use turns this
   home's shortcut off; voice off stops the line being read; controls: another failure, a listening already gone,
   another home's shortcut, voice on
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
             'CMUX_SURFACE_ID', 'CMUX_PANEL_ID', 'CMUX_WORKSPACE_ID', 'CMUX_BUNDLED_CLI_PATH', 'CLAUDE_PROJECT_DIR',
             'CMUX_SOCKET_CAPABILITY', 'CMUX_SOCKET_PATH'):
    os.environ.pop(name, None)
os.environ['ORBIT_VOICE'] = 'off'                   # nothing said aloud from this run
os.environ['ORBIT_LISTEN_CUES'] = 'off'

from harness import hotkey, listen, voice  # noqa: E402
from harness.store import Store  # noqa: E402

FAILED = []


def check(label, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + label + ('' if ok else '  ' + str(detail)[:500]))
    if not ok:
        FAILED.append(label)


WORK = Path(tempfile.mkdtemp(prefix='orbit-listen-'))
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
sys.exit(0)
''')
FAKE.chmod(0o755)
TREE, SCREENS, LOG = WORK / 'tree.json', WORK / 'screens.json', WORK / 'cmux.log'
os.environ.update(FAKE_CMUX_TREE=str(TREE), FAKE_CMUX_SCREENS=str(SCREENS), FAKE_CMUX_LOG=str(LOG))
CLAUDE = '✻ Welcome to Claude Code\n\n> \n  ⏵⏵ bypass permissions on · ? for shortcuts'
CODEX = '>_ OpenAI Codex (v0.172.0)\n\n> Ask Codex to do anything\n  ← for agents · ? for shortcuts'
LISTENING = CODEX.replace('? for shortcuts', '● listening · /voice mute · /voice stop')
SHELL = 'Last login: Thu Dec  3 15:00\nsean@mac ~ % '


def surface(sid, title):
    return {'id': sid, 'type': 'terminal', 'title': title}


SPACES = [{'id': 'WA', 'index': 0, 'title': '브레인', 'panes': [{'id': 'PA', 'surfaces': [surface('A1', '세션 목록')]}]},
          {'id': 'WB', 'index': 1, 'title': '루미 위젯', 'panes': [{'id': 'PB', 'surfaces': [surface('B1', '위젯')]}]},
          {'id': 'WC', 'index': 2, 'title': '서버 셸', 'panes': [{'id': 'PC', 'surfaces': [surface('C1', 'zsh')]}]}]


def world(active='A1', **screens):
    owner = next(w['id'] for w in SPACES for p in w['panes'] for s in p['surfaces'] if s['id'] == active)
    TREE.write_text(json.dumps({'active': {'surface_id': active, 'workspace_id': owner, 'window_id': 'W1'},
                                'windows': [{'id': 'W1', 'index': 0, 'current': True, 'workspaces': SPACES}]},
                               ensure_ascii=False))
    SCREENS.write_text(json.dumps(dict({'A1': CLAUDE, 'B1': CODEX, 'C1': SHELL}, **screens), ensure_ascii=False))
    if LOG.exists():
        LOG.unlink()


def cmux_calls():
    return [json.loads(line) for line in LOG.read_text().splitlines()] if LOG.exists() else []


ENV = dict(os.environ, CMUX_BUNDLED_CLI_PATH=str(FAKE))
home = WORK / 'home'
store = Store(home)


# ① when a listening ends -------------------------------------------------------------------------------------------
def tone(level, seconds):
    """Chunks of STEP seconds at one loudness (a square wave of that amplitude has that RMS)."""
    import array
    n = int(listen.RATE * listen.STEP)
    chunk = array.array('h', [level if i % 2 else -level for i in range(n)]).tobytes()
    return [chunk] * int(round(seconds / listen.STEP))


ROOM, VOICE = 120, 3000
pcm, why, ear = listen.record('listen', iter(tone(ROOM, 0.5) + tone(VOICE, 1.0) + tone(ROOM, 5)))
check('① listen: the words, then %.1f s of quiet ends it' % listen.QUIET_END,
      why == 'quiet' and ear.heard and abs(ear.seconds - (1.5 + listen.QUIET_END)) < 0.11, (why, ear.seconds))
pcm, why, ear = listen.record('listen', iter(tone(VOICE, 1.0) + tone(ROOM, 5)))
check('① listen: words from the very first moment are still told from the room', why == 'quiet' and ear.heard,
      (why, ear.voice))
pcm, why, ear = listen.record('listen', iter(tone(ROOM, 20)))
check('① listen: nothing heard in %d s ends it, heard false' % listen.START_WAIT,
      why == 'nothing' and not ear.heard and abs(ear.seconds - listen.START_WAIT) < 0.11, (why, ear.seconds))
pcm, why, ear = listen.record('listen', iter(tone(ROOM, 0.5) + tone(VOICE, 0.1) + tone(ROOM, 10)))
check('① control: a click shorter than %.1f s is not words' % listen.MIN_VOICE, why == 'nothing' and not ear.heard,
      (why, ear.voice))
ticks = [0]


def after(seconds):
    def stopped():
        ticks[0] += 1
        return ticks[0] * listen.STEP >= seconds
    ticks[0] = 0
    return stopped


pcm, why, ear = listen.record('hold', iter(tone(VOICE, 1.0) + tone(ROOM, 3.0) + tone(VOICE, 1)), after(4.5))
check('① hold: a quiet moment does not end it; letting go does', why == 'let go' and abs(ear.seconds - 4.5) < 0.11,
      (why, ear.seconds))
pcm, why, ear = listen.record('hold', iter(tone(ROOM, 0.2) + tone(VOICE, 1.0) + tone(ROOM, 5)), after(0.2))
check('① hold: a tap shorter than %.1f s listens on until the words end' % listen.HOLD_TAP,
      why == 'quiet' and ear.how == 'listen' and ear.heard, (why, ear.how))
pcm, why, ear = listen.record('listen', iter(tone(VOICE, 0.5) + tone(VOICE, 5)), after(1.0))
check('① listen: a second press ends it at once', why == 'pressed again' and abs(ear.seconds - 1.0) < 0.11,
      (why, ear.seconds))
def says(word, seconds):
    def stopped():
        ticks[0] += 1
        return word if ticks[0] * listen.STEP >= seconds and ticks[0] * listen.STEP < seconds + listen.STEP else False
    ticks[0] = 0
    return stopped


pcm, why, ear = listen.record('hold', iter(tone(ROOM, 0.2) + tone(VOICE, 1.0) + tone(ROOM, 5)), says('tap', 0.8))
check('① "tap" from the keys: listens on although %.1f s of sound was already recorded (the keys timed it)' % 0.8,
      why == 'quiet' and ear.how == 'listen', (why, ear.how))
pcm, why, ear = listen.record('hold', iter(tone(VOICE, 5)), says('let go', 0.2))
check('① "let go" from the keys ends a hold at once, even with less than %.1f s recorded (the microphone opened late)'
      % listen.HOLD_TAP, why == 'let go' and ear.seconds < listen.HOLD_TAP, (why, ear.seconds))
pcm, why, ear = listen.record('listen', iter(tone(VOICE, 5)), says('cancel', 0.3))
check('① "cancel" ends it as cancelled', why == 'cancelled', why)
saved = listen.MAX_SECONDS
listen.MAX_SECONDS = 2.0
pcm, why, ear = listen.record('hold', iter(tone(VOICE, 10)))
listen.MAX_SECONDS = saved
check('① the cap ends a hold whose release never came', why == 'limit', why)

# ② the shortcut's press and release ------------------------------------------------------------------------------
events = []
live = set()


clock = [0.0]


def at(seconds):
    clock[0] = seconds
    return seconds


def fake_trigger(how):
    def start(h):
        pid = 1000 + len(events)
        live.add(pid)
        events.append(('start', h, pid))
        return pid

    def stop(pid, why='let go'):
        events.append(('stop', pid, why))
        if why != 'tap':                              # a tap listens on
            live.discard(pid)
    return hotkey.Trigger(start, stop, lambda pid: pid in live, lambda: how, clock=lambda: clock[0])


del events[:]
t = fake_trigger('hold')
seen = [(at(0), t.pressed())[1], (at(0.3), t.pressed())[1], (at(1.5), t.released())[1]]
check('② hold: the press starts it, a repeat while held starts nothing, the release stops it',
      seen == ['started', 'busy', 'stopped'] and events == [('start', 'hold', 1000), ('stop', 1000, 'let go')],
      (seen, events))
del events[:]
live.clear()
t = fake_trigger('hold')
seen = [(at(0), t.pressed())[1], (at(0.1), t.released())[1]]
check('② hold: let go within %.1f s it was a tap (timed on the keys): "tap", it listens on' % hotkey.HOLD_TAP,
      seen == ['started', 'tap'] and events[-1] == ('stop', 1000, 'tap') and 1000 in live, (seen, events))
check('② the shortcut\'s way is auto when nothing is set (the press chooses)', listen.BUILT_IN_HOW == 'auto'
      and listen.how_now(store) == 'auto', listen.how_now(store))
del events[:]
live.clear()
t = fake_trigger('auto')
seen = [(at(0), t.pressed())[1], (at(0.12), t.released())[1]]
check('② auto, one short tap: a hold is started (no word lost while deciding), then "tap": it listens once',
      seen == ['started', 'tap'] and events == [('start', 'hold', 1000), ('stop', 1000, 'tap')] and 1000 in live,
      (seen, events))
seen = [(at(5), t.pressed())[1]]
check('② auto: a press while that listening runs ends it at once (what was said is sent)',
      seen == ['stopped'] and events[-1] == ('stop', 1000, 'stop'), (seen, events))
del events[:]
live.clear()
t = fake_trigger('auto')
seen = [(at(10), t.pressed())[1], (at(12.5), t.released())[1]]
check('② auto, held: listens while held, the release ends it ("let go")',
      seen == ['started', 'stopped'] and events == [('start', 'hold', 1000), ('stop', 1000, 'let go')], (seen, events))
del events[:]
live.clear()
t = fake_trigger('auto')
seen = [(at(20), t.pressed())[1], (at(20.1), t.released())[1], (at(20.35), t.pressed())[1], (at(20.45), t.released())[1]]
check('② auto, two taps: the tap\'s listening is cancelled (nothing sent) and the conversation starts',
      seen == ['started', 'tap', 'conversation', None] and events == [
          ('start', 'hold', 1000), ('stop', 1000, 'tap'), ('stop', 1000, 'cancel'), ('start', 'continuous', 1003)],
      (seen, events))
seen = [(at(40), t.pressed())[1], (at(40.1), t.released())[1]]
check('② auto: in the conversation one press ends it', seen == ['stopped', None]
      and events[-1] == ('stop', 1003, 'stop'), (seen, events))
del events[:]
live.clear()
t = fake_trigger('auto')
seen = [(at(50), t.pressed())[1], (at(50.1), t.released())[1], (at(51.2), t.pressed())[1]]
check('② control: two taps %.1f s apart are not a double tap (the second ends the first, no conversation)' % 1.2,
      seen == ['started', 'tap', 'stopped'] and not any(e[1] == 'continuous' for e in events if e[0] == 'start'),
      (seen, events))
del events[:]
live.clear()
t = fake_trigger('auto')
seen = [(at(60), t.pressed())[1], (at(60.6), t.pressed())[1], (at(61.0), t.released())[1]]
check('② control: the key repeating while held is not a second press (no conversation, a hold let go)',
      seen == ['started', 'busy', 'stopped'] and events[-1] == ('stop', 1000, 'let go'), (seen, events))
del events[:]
live.clear()
t = fake_trigger('auto')
seen = [(at(70), t.pressed())[1]]
live.clear()                                          # its release was never seen; it ended by itself
seen.append((at(75), t.pressed())[1])
check('② control: a release that never came does not leave the key dead (a later press starts anew)',
      seen == ['started', 'started'], (seen, events))
del events[:]
live.clear()
t = fake_trigger('listen')
seen = [(at(100), t.pressed())[1], (at(100.1), t.released())[1], (at(103), t.pressed())[1]]
check('② listen: the press starts it, the release does nothing, a second press stops it',
      seen == ['started', None, 'stopped'] and events == [('start', 'listen', 1000), ('stop', 1000, 'stop')],
      (seen, events))
del events[:]
live.clear()
t = fake_trigger('listen')
at(110)
t.pressed()
t.released()
live.clear()                                         # it ended by itself (the words ended)
seen = [(at(115), t.pressed())[1]]
check('② a press after it ended starts a new one', seen == ['started'] and [e[0] for e in events] == ['start', 'start'],
      events)
real = hotkey.trigger_for(home, ['true'], {}, WORK / 'hotkey-test.log')
real._stop(4242)
check('② the stop is the file the listening reads', listen.stop_file(home, 4242).read_text() == 'let go'
      and listen.stop_file(home, 4242).parent == home / 'voice')
real._stop(4242, 'cancel')
check('② …and says how to end ("cancel" for a double tap)', listen.stop_file(home, 4242).read_text() == 'cancel')
listen.stop_file(home, 4242).unlink()
check('② control: "recording" is false for a pid that is not recording', not real._recording(4242))
slow = hotkey.trigger_for(home, [sys.executable, '-c', 'import time; time.sleep(3)'], {}, WORK / 'hotkey-test.log')
sleeper = slow._start('listen')                       # alive, its microphone never opened (no recording file)
young = slow._recording(sleeper)
os.kill(sleeper, 9)
os.waitpid(sleeper, 0)                                # reaped (the login item ignores SIGCHLD so the system reaps)
check('② a listening just started counts as recording before its microphone opens (a double tap can come first)',
      young, sleeper)
check('② control: once that process is gone it is not recording', not slow._recording(sleeper))


def stop_after(seconds):
    """A source that leaves this process's stop file after some seconds of sound, as the shortcut's release does."""
    chunks = tone(VOICE, 10)
    for index, chunk in enumerate(chunks):
        if index == int(seconds / listen.STEP):
            listen.stop_file(home).write_text('let go')
        yield chunk


heard_files = []


def transcriber_says(text):
    def write_down(path):
        heard_files.append(Path(path))
        check('④ the engine reads a 16 kHz mono WAV', Path(path).suffix == '.wav' and Path(path).exists())
        return text
    return write_down


said, typed, copied = [], [], []


def go_listen(text, how='hold', source=None, stopped=None, typer=None, transcriber=None, active='A1', **screens):
    world(active, **screens)
    del said[:], typed[:], copied[:]
    return listen.turn(store, how, ENV, source=source or iter(tone(VOICE, 1.0) + tone(ROOM, 3)),
                       stopped=stopped or after(1.5), transcriber=transcriber or transcriber_says(text),
                       speak=said.append, typer=typer or (lambda target, steps: typed.append((target['target'], steps))),
                       copy=lambda words: copied.append(words) or True,
                       spawn=lambda target, steps: typed.append((target['target'], steps)) or 1)


out = listen.turn(store, 'hold', ENV, source=stop_after(1.0), transcriber=transcriber_says('테스트 돌려 줘'),
                  speak=said.append, typer=lambda target, steps: typed.append((target['target'], steps)),
                  copy=copied.append)
check('② a listening started without the shortcut stops on its stop file too (and removes it)',
      out.get('ended') == 'let go' and not listen.stop_file(home).exists()
      and not listen.recording_file(home).exists(), out)


def word_after(word, seconds):
    for index, chunk in enumerate(tone(VOICE, 10)):
        if index == int(seconds / listen.STEP):
            listen.stop_file(home).write_text(word)
        yield chunk


del said[:], typed[:], copied[:]
written = []
out = listen.turn(store, 'hold', ENV, source=word_after('cancel', 0.3),
                  transcriber=lambda path: written.append(path) or '보내지면 안 됨', speak=said.append,
                  typer=lambda target, steps: typed.append((target['target'], steps)), copy=copied.append)
check('② a double tap\'s first listening ends cancelled: nothing written down, typed, copied or said',
      out.get('did') == 'cancelled' and not written and not typed and not copied and not said
      and not listen.stop_file(home).exists(), (out, said))
out = listen.turn(store, 'auto', ENV, source=iter(tone(ROOM, 0.5) + tone(VOICE, 1.0) + tone(ROOM, 3)),
                  transcriber=transcriber_says(''), speak=said.append, copy=copied.append)
check('② auto called (not pressed) listens as listen: the words, then quiet', out.get('how') == 'listen'
      and out.get('ended') == 'quiet', out)

# ③ what was heard, done ------------------------------------------------------------------------------------------
out = go_listen('루미 위젯으로 옮겨 줘')
calls = cmux_calls()
check('③ a move moves (cmux select-workspace WB) and types nothing',
      out['did'] == 'move' and any('select-workspace' in c and 'WB' in c for c in calls) and not typed, (out, calls))
out = go_listen('올빗 듣기 홀드로')
check('③ "올빗 듣기 홀드로" sets hold for every session, says so, types nothing',
      out['did'] == 'switch' and listen.how_now(store) == 'hold' and '홀드' in out['reason'] and not typed, out)
voice.set_listen(store, 'listen')
out = go_listen('코덱스 멈춰', B1=LISTENING)
check('③ "코덱스 멈춰" goes to the Codex voice switch (/voice mute into B1)',
      out['did'] == 'codex' and typed and typed[0][0] == 'B1' and ('text', '/voice mute') in typed[0][1], (out, typed))
out = go_listen('테스트 돌려 줘')
check('③ anything else is typed into the Claude Code pane the keyboard is in, then Enter; said "보냈어요"',
      out['did'] == 'sent' and typed == [('A1', [('text', '테스트 돌려 줘'), ('key', 'enter')])] and said == ['보냈어요.'],
      (out, typed, said))
for leader in ('codex', 'zsh'):
    rows = '11 22 /usr/bin/login\n22 22 /local/bin/' + leader + '\n33 22 /other/bin/codex'
    foreground = listen.foreground_process('ttys028', lambda argv, env: (0, rows), {})
    check('③ foreground process on the pane tty: ' + leader, foreground == (leader, '22'), foreground)
out = go_listen('README 고쳐 줘', active='B1')
check('③ …and into a Codex pane the same way', out['did'] == 'sent' and typed and typed[0][0] == 'B1', (out, typed))
out = go_listen('ls -la 해 줘', active='C1')
check('③ from a shell: dictation reaches the remembered Codex pane',
      out['did'] == 'sent' and typed[0][0] == 'B1' and not copied, (out, typed))
def change_focus(path):
    world('B1')
    return '처음 선택한 세션으로'


out = go_listen('처음 선택한 세션으로', active='A1', transcriber=change_focus)
check('③ changing focus during transcription leaves the utterance with its original Claude pane',
      out['did'] == 'sent' and typed[0][0] == 'A1', out)
world('B1')
listen.selected_session(store, ENV)
out = go_listen('닫힌 세션', active='C1', B1=SHELL)
check('③ a remembered pane that returned to its shell receives nothing',
      out['did'] == 'kept' and not typed and copied == ['닫힌 세션'], out)


def refuse(target, steps):
    raise RuntimeError('typing failed (cmux exit 1: Error: the agent prompt holds text someone is typing, so nothing was sent.)')


out = go_listen('테스트 돌려 줘', typer=refuse)
check("③ control: a draft stays untouched; the message goes to the selected agent inbox",
      out['did'] == 'queued' and not copied and
      ['agent', 'message', 'A1', '--from', 'Orbit', '--', '테스트 돌려 줘'] in cmux_calls(), (out, said))
world('A1')
del said[:], typed[:], copied[:]
out = listen.act(store, '테스트 돌려 줘', dict(ENV, CMUX_BUNDLED_CLI_PATH='/missing-cmux'), speak=said.append, typer=refuse, copy=copied.append)
check('③ control: outside cmux nothing is typed; the words go to the clipboard', out['did'] == 'kept' and copied,
      out)

# ④ nothing heard, Whisper's quiet words, no engine ----------------------------------------------------------------
del heard_files[:]
out = go_listen('안 불려야 함', how='listen', source=iter(tone(ROOM, 20)))
check('④ nothing heard: the engine is not called, nothing typed, "아무 말도 못 들었어요" said',
      out['did'] == 'nothing' and not heard_files and not typed and said == ['아무 말도 못 들었어요.'], (out, said))
out = go_listen('시청해 주셔서 감사합니다.', how='listen', source=iter(tone(ROOM, 0.5) + tone(VOICE, 0.5) + tone(ROOM, 3)))
check('④ what Whisper writes for a short noise is dropped, not sent', out['did'] == 'nothing' and not typed
      and out.get('dropped'), out)
out = go_listen('감사합니다 진짜 고마워 이 테스트 꼭 돌려 줘', how='listen')
check('④ control: real words that start with 감사합니다 are sent', out['did'] == 'sent', out)
del said[:]
out = listen.turn(store, 'listen', ENV, source=iter(tone(VOICE, 1)), speak=said.append)
check('④ no STT engine: said, nothing recorded or typed', out['did'] == 'no engine' and 'whisper' in out['reason'], out)
check('④ the recording is removed once written down', heard_files and not any(p.exists() for p in heard_files)
      and not list((home / 'voice').glob('listen.*')), [str(p) for p in heard_files])

# ⑤ how the listening ends, said -------------------------------------------------------------------------------------
cases = {'올빗 듣기 홀드로': 'hold', '듣기 방식 리슨으로 바꿔 줘': 'listen', '올빗 듣기 모드를 탭으로': 'listen',
         'listen hold': 'hold', '받아쓰기 홀드로 해 줘': 'hold', '올빗 듣기 자동으로': 'auto', 'listen auto': 'auto'}
wrong = {t: voice.listen_control(t) for t, want in cases.items() if voice.listen_control(t) != want}
check('⑤ the ways of saying it', not wrong, wrong)
controls = ['듣기 평가 문제 만들어 줘', '보이스 홀드로', '올빗 음성 꺼', '홀드로 바꿔 줘', '듣기 홀드 기능을 구현해 줘',
            '올빗 음성 자동으로', '듣기 자동화 스크립트 만들어 줘']
leaked = [t for t in controls if voice.listen_control(t)]
check('⑤ controls: work for the model, Claude\'s /voice and Orbit\'s voice switch are not this', not leaked, leaked)

# ⑥ the shortcut's keys ---------------------------------------------------------------------------------------------
ok_keys = {'ctrl+shift+space': (49, 0x1200), 'Shift+Ctrl+Space': (49, 0x1200), 'option+cmd+f19': (80, 0x900),
           'f19': (80, 0)}
bad = {k: hotkey.parse(k)[:2] for k, want in ok_keys.items() if hotkey.parse(k)[:2] != want}
check('⑥ keys joined by + (any order, any case)', not bad, bad)
refused = []
for spec in ('space', 'a', 'ctrl+banana', 'hyper+space', ''):
    try:
        hotkey.parse(spec)
    except ValueError:
        refused.append(spec)
check('⑥ controls: a bare letter or space, an unknown key or modifier, nothing', len(refused) == 5, refused)
check('⑥ built in: two keys, option+space (not ctrl+space, the input source switch; not cmd+space, Spotlight)',
      hotkey.BUILT_IN_KEY == 'option+space' and hotkey.parse(hotkey.BUILT_IN_KEY)[:2] == (49, 0x800)
      and hotkey.status(store)['key'] == 'option+space', hotkey.status(store))
heard_refusal = []
line = hotkey.refused(home, 'option+space', 'another app already uses option+space', say=heard_refusal.append)
noted = json.loads(hotkey.status_file(home).read_text())
check('⑥ keys another app holds: noted for status and said aloud ("옵션 스페이스" … "다른 키를 골라 주세요")',
      noted.get('registered') is False and 'another app' in noted.get('error', '') and heard_refusal == [line]
      and '옵션 스페이스' in line and '다른 키' in line, (noted, heard_refusal))
hotkey.status_file(home).unlink()



for duration in (0.1, 1.5):
    events.clear()
    live.clear()
    trigger = fake_trigger('walkie')
    at(0)
    trigger.pressed()
    at(duration)
    check('walkie: release ends recording even after %.1f seconds' % duration,
          trigger.released() == 'stopped' and events[-1][-1] == 'let go', events)
check('spoken walkie and continuous modes',
      voice.listen_control('올빗, 워키토키 모드로 바꿔 줘.') == 'walkie'
      and voice.listen_control('올빗 연속 모드로') == 'continuous')

# ⑧ continuous ------------------------------------------------------------------------------------------------------
def heard_in_turns(*texts):
    left = list(texts)
    return lambda path: left.pop(0) if left else ''


def press_after(seconds):
    count = [0]

    def stopped():
        count[0] += 1
        return count[0] * listen.STEP >= seconds
    return stopped


def conv(texts, sound, stopped=None, speaking=lambda: False, mode='continuous'):
    world('A1')
    del said[:], typed[:], copied[:]
    return listen.converse(store, ENV, iter(sound), stopped or (lambda: False), heard_in_turns(*texts), said.append,
                           typer=lambda target, steps: typed.append((target['target'], steps)),
                           copy=copied.append, play=lambda name: None, speaking=speaking, mode=mode)


talk = tone(VOICE, 1.0) + tone(ROOM, 2.0)
out = conv(['한 문장'], tone(VOICE, .8) + tone(ROOM, 1.4) + talk)
check('continuous: a mid-sentence breath stays in one message without a spoken receipt',
      len(typed) == 1 and '보냈어요.' not in said and 'stt_ms' in out['turns'][0], out)
out = conv(['마지막 문장'], talk, press_after(1.45))
check('continuous: stop submits the final words before the silence threshold', len(typed) == 1, out)
store.preference('voice.explicit_send', 'on')
out = conv(['처음에는', '이렇게 생각했는데', '조금 더 볼게요. 올빗, 전송.'],
           talk + tone(ROOM, 14) + talk + tone(ROOM, 9) + talk)
check('explicit send: long thinking pauses yield a single message on the spoken command',
      [t[1][0][1] for t in typed] == ['처음에는 이렇게 생각했는데 조금 더 볼게요.'], out)
out = conv(['보내지 마세요', '그만 들어'], talk * 2)
check('explicit send: stopping with a draft does not submit it', not typed and copied == ['보내지 마세요'], out)
store.preference('voice.explicit_send', 'off')
def switch_sessions():
    yield from talk
    world('B1')
    yield from talk
    world('C1')
    yield from talk


for mode, targets in [('continuous', ['A1', 'B1', 'B1']), ('pinned', ['A1', 'A1', 'A1'])]:
    out = conv(['첫 문장', '두 번째 문장', '세 번째 문장'], switch_sessions(), mode=mode)
    check('⑧ ' + mode + ': Claude → Codex → shell between utterances',
          [turn.get('pane') for turn in out['turns']] == targets and not copied, out)

def spoken_switches():
    yield from talk
    world('B1')
    yield from talk * 3


out = conv(['올빗, 이 세션에 고정해 줘.', '첫 문장', '올빗 선택한 세션 따라가', '다음 문장'], spoken_switches())
check('⑧ spoken pin and follow take effect in order without another shortcut press',
      [(t['did'], t.get('pane')) for t in out['turns']] ==
      [('switch', None), ('sent', 'A1'), ('switch', None), ('sent', 'B1')], out)
out = conv(['올빗 워키토키 모드로', '보내면 안 됨'], talk * 2, mode='pinned')
check('⑧ switching to walkie by voice ends a pinned conversation and saves the new shortcut mode',
      listen.how_now(store) == 'walkie' and not typed and len(out['turns']) == 1, out)

out = conv(['테스트 돌려 줘', '린트도 돌려 줘'], talk + talk + tone(ROOM, 1), press_after(5.8))
check('⑧ continuous: each stretch of words is written down and sent, turn after turn, until the second press',
      out['ended'] == 'stopped' and [t[1][0][1] for t in typed] == ['테스트 돌려 줘', '린트도 돌려 줘'], (out, typed))
out = conv(['테스트 돌려 줘'], tone(ROOM, 12) + talk + tone(ROOM, 1), press_after(15.2))
check('⑧ continuous: a quiet room longer than %d s does not end it and says nothing' % listen.START_WAIT,
      out['ended'] == 'stopped' and len(typed) == 1 and '아무 말도' not in ' '.join(said), (out, said))
out = conv(['그만 들어', '안 보내져야 함'], talk + talk + tone(ROOM, 3))
check('⑧ continuous: "그만 들어" ends it; nothing after it is sent', out['ended'] == 'said stop' and not typed, (out, typed))
ticks2 = [0]


def orbit_talks():
    ticks2[0] += 1
    return ticks2[0] * listen.STEP * 4 < 1.2               # Orbit speaks over the first stretch of sound
out = conv(['내 목소리가 아님', '테스트 돌려 줘'], talk + talk + tone(ROOM, 1), press_after(5.8), speaking=orbit_talks)
check("⑧ continuous: what is heard while Orbit speaks is dropped (its own words are not sent back)",
      [t[1][0][1] for t in typed] == ['내 목소리가 아님'] or [t[1][0][1] for t in typed] == ['테스트 돌려 줘'], typed)
check('⑧ …only the stretch after Orbit stopped speaking was written down', len(typed) == 1, typed)
del events[:]
live.clear()
t = fake_trigger('continuous')
seen = [t.pressed(), t.released(), t.pressed()]
check('⑧ the shortcut in continuous: press starts, release nothing, press again stops',
      seen == ['started', None, 'stopped'], seen)
starts = []
listen.start_detached = lambda home, how='continuous', environ=None: starts.append(how) or 4321
out = voice.on_prompt(store, {'prompt': '올빗 대화 모드 켜', 'session_id': 's'}, speak=said.append)
check('⑧ "올빗 대화 모드 켜" typed or said is answered by Orbit (blocked)', out and out['decision'] == 'block', out)
check('⑧ …and starts a continuous listening away from the session', starts == ['continuous'], starts)
listen.stop_file(home, os.getpid()).parent.mkdir(parents=True, exist_ok=True)
listen.recording_file(home, os.getpid()).write_text('continuous')
out = voice.on_prompt(store, {'prompt': '그만 들어', 'session_id': 's'}, speak=said.append)
check('⑧ "그만 들어" asks every running listening to end (its stop file)', listen.stop_file(home, os.getpid()).exists()
      and out['decision'] == 'block', out)
for leftover in (listen.stop_file(home, os.getpid()), listen.recording_file(home, os.getpid())):
    leftover.unlink()
check('⑧ controls: "대화 모드 컴포넌트 만들어 줘", "그만해" are not this',
      not voice.converse_control('대화 모드 컴포넌트 만들어 줘') and not voice.converse_control('그만해'))


# ⑦ through the real prompt hook ----------------------------------------------------------------------------------
def hook(payload):
    return subprocess.run([sys.executable, '-m', 'harness.cli', '--home', str(home), 'hook', 'prompt', '--host',
                           'claude'], input=json.dumps(payload), capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, PYTHONPATH=str(ROOT), CLAUDE_CODE_ENTRYPOINT='cli'), cwd=str(WORK))


done = hook({'session_id': 'h-1', 'cwd': str(WORK), 'prompt': '올빗 듣기 홀드로'})
out = json.loads(done.stdout or '{}')
check('⑦ through the prompt hook: "올빗 듣기 홀드로" is answered by Orbit (blocked) and set for every session',
      out.get('decision') == 'block' and listen.how_now(Store(home)) == 'hold', (done.stdout, done.stderr[-400:]))
done = hook({'session_id': 'h-2', 'cwd': str(WORK), 'prompt': '듣기 평가 문제 만들어 줘'})
check('⑦ control: work for the model is not blocked', '"block"' not in done.stdout, done.stdout)

# the real shortcut (opt-in) ------------------------------------------------------------------------------------------
if os.environ.get('ORBIT_LISTEN_REAL') == '1' and sys.platform == 'darwin':
    real_home = WORK / 'real'
    program = WORK / 'fake-orbit'
    program.write_text('#!/bin/sh\necho "$@" >> "%s"\n' % (WORK / 'started.txt'))
    program.chmod(0o755)
    code = ('import sys; sys.path.insert(0, %r); from harness import hotkey; '
            'sys.exit(hotkey.run(%r, "ctrl+option+cmd+f19", [%r]))' % (str(ROOT), str(real_home), str(program)))
    item = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for _ in range(50):
        if hotkey.status_file(real_home).exists():
            break
        time.sleep(.1)
    noted = json.loads(hotkey.status_file(real_home).read_text()) if hotkey.status_file(real_home).exists() else {}
    pressed = subprocess.run(['osascript', '-e', 'tell application "System Events" to key code 80 using '
                              '{command down, option down, control down}'], capture_output=True, text=True)
    time.sleep(1.5)
    item.terminate()
    log_text = item.communicate(timeout=5)[0]
    started = (WORK / 'started.txt').read_text() if (WORK / 'started.txt').exists() else ''
    check('REAL the shortcut is registered and a press starts "listen --how hold --from-hotkey" (auto: a hold first)',
          noted.get('registered') is True and 'listen --how hold --from-hotkey' in started,
          (noted, pressed.stderr, log_text[-300:], started))

# ⑭ off means off; a model gone from this Mac is said, never fetched in the middle --------------------------------
import plistlib  # noqa: E402
from harness import service, voice_engines  # noqa: E402
from harness.continuity import update_settings  # noqa: E402


def model_gone(path):
    error = voice_engines.ModelMissing('whisper has no model on this Mac (it runs offline; cosmos-orbit voice install '
                                       'whisper fetches it again)')
    error.engine = 'whisper'
    raise error


def engine_fails(path):
    raise RuntimeError('fake failed (exit 4)')


out = go_listen('', transcriber=model_gone)
check('⑭ the model gone from this Mac: said to install it again (위스퍼), nothing typed or copied',
      out['did'] == 'no model' and any('인스톨 위스퍼' in s for s in said) and not typed and not copied, (out, said))
out = go_listen('', transcriber=engine_fails)
check('⑭ control: another failure is "받아 적지 못했어요"', out['did'] == 'not written' and '받아 적지 못했어요.' in said,
      (out, said))
world('A1')
del said[:], typed[:], copied[:]
out = listen.converse(store, ENV, iter(talk + talk + talk + tone(ROOM, 1)), lambda: False, model_gone, said.append,
                      typer=lambda target, steps: typed.append((target['target'], steps)), copy=copied.append,
                      play=lambda name: None, speaking=lambda: False)
check('⑭ in a conversation: said once and the conversation ends (every turn would fail the same way)',
      out['ended'] == 'no model' and sum('인스톨 위스퍼' in s for s in said) == 1 and not typed, (out, said))

PLIST = WORK / 'LaunchAgents' / (hotkey.LABEL + '.plist')
real_plist, real_bootout = hotkey._plist, service._launchd_bootout
hotkey._plist = lambda: PLIST
booted = []
service._launchd_bootout = lambda label: booted.append(label) or True


def login_item(for_home):
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open('wb') as handle:
        plistlib.dump({'Label': hotkey.LABEL, 'ProgramArguments': ['cosmos-orbit', '--home', str(for_home), 'voice',
                                                                    'hotkey', 'run']}, handle)


LISTENER = '''
import os, sys, time
from pathlib import Path
where, told = Path(sys.argv[1]), Path(sys.argv[2])
rec, stop = where / ('listen.%d.rec' % os.getpid()), where / ('listen.%d.stop' % os.getpid())
rec.write_text('continuous')
deadline = time.time() + 20
while not stop.exists() and time.time() < deadline:
    time.sleep(.05)
told.write_text(stop.read_text() if stop.exists() else 'never asked')
for path in (stop, rec):
    if path.exists():
        path.unlink()
'''


def a_listening(tag):
    """A process standing for a conversation the shortcut started: it records until its stop file says a word."""
    told = WORK / ('told-%s.txt' % tag)
    process = subprocess.Popen([sys.executable, '-c', LISTENER, str(home / 'voice'), str(told)])
    deadline = time.time() + 5
    while not listen.recording_file(home, process.pid).exists() and time.time() < deadline:
        time.sleep(.05)
    return process, told


login_item(home)
process, told = a_listening('off')
done = hotkey.uninstall(store)
process.wait(timeout=10)
check('⑭ shortcut off: the login item is stopped and gone, and the conversation it started ends cancelled '
      '(nothing sent, the microphone closed)', not PLIST.exists() and booted == [hotkey.LABEL]
      and done.get('listening_ended') == 1 and 'still_listening' not in done and told.read_text() == 'cancel',
      (done, told.read_text() if told.exists() else None))
gone = subprocess.Popen([sys.executable, '-c', 'pass'])
gone.wait()
listen.recording_file(home, gone.pid).write_text('listen')
done = hotkey.uninstall(store)
check('⑭ control: a listening already gone is not counted (its leftover record)', done.get('listening_ended') == 0,
      done)
listen.recording_file(home, gone.pid).unlink()

EAR = WORK / 'ear-fake'
EAR.write_text('#!/bin/sh\nexit 0\n')
EAR.chmod(0o755)


def own_ear(section):
    section.setdefault('engines', {})['earfake'] = {'kind': 'stt', 'transcribe': [str(EAR), '{audio}', '{out}']}


update_settings(store, own_ear, 'voice')
voice_engines.select(store, 'earfake')
login_item(home)
process, told = a_listening('remove')
done = voice_engines.remove(store, 'earfake')
process.wait(timeout=10)
check('⑭ removing the listening engine in use turns this home\'s shortcut off (the keys back to other apps) and '
      'ends the listening', (done.get('hotkey') or {}).get('hotkey') == 'off' and not PLIST.exists()
      and told.read_text() == 'cancel' and done['now'] == {'stt': None}, done)
voice_engines.select(store, 'earfake')
login_item(WORK / 'another-home')
done = voice_engines.remove(store, 'earfake')
check('⑭ control: another Orbit home\'s shortcut on the same Mac is left on', PLIST.exists() and 'hotkey' not in done,
      done)
PLIST.unlink()
hotkey._plist, service._launchd_bootout = real_plist, real_bootout

speaker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
(voice._dir(home) / ('%s.%d.pid' % (voice._slug('s-off'), speaker.pid))).write_text(str(speaker.pid))
voice.configure(store, 'global', mode='on')
time.sleep(.3)
kept_on = speaker.poll() is None
changed = voice.configure(store, 'global', mode='off')
try:
    speaker.wait(timeout=5)
except subprocess.TimeoutExpired:
    speaker.kill()
check('⑭ voice off: the line being read stops now, not at its end', changed.get('stopped') == 1
      and speaker.returncode is not None, changed)
check('⑭ control: voice on leaves it reading', kept_on)
voice.configure(store, 'global', mode='auto')

store.close()
# ⑬ outside cmux (a login item) with cmux's own setting untouched: a pane's pass, kept by the hook, is lent
from harness import go  # noqa: E402
GUARD = WORK / 'cmux-guarded'
GUARD.write_text('''#!/usr/bin/env python3
import os, sys
if os.environ.get('CMUX_SOCKET_CAPABILITY') != 'pass-live':
    print('Error: ERROR: 액세스 거부됨 - cmux 내부에서 시작된 프로세스만 연결할 수 있습니다', file=sys.stderr)
    sys.exit(1)
os.execv(sys.argv[0].replace('cmux-guarded', 'cmux'), [sys.argv[0]] + sys.argv[1:])
''')
GUARD.chmod(0o755)
world(active='A1', A1=CLAUDE)
access_home = WORK / 'access'
outside = dict(os.environ, PATH='/usr/bin:/bin', CMUX_BUNDLED_CLI_PATH=str(GUARD))
check('⑬ control: outside cmux with no pass kept, cmux refuses (no layout)',
      go.lend_access(access_home, dict(outside)) is None and go.layout(dict(outside)) is None)
pane_env = {'CMUX_SOCKET_CAPABILITY': 'pass-dead', 'CMUX_SURFACE_ID': 'S-old', 'CMUX_BUNDLED_CLI_PATH': str(GUARD)}
check('⑬ a pane\'s hook keeps its pass', go.remember_access(access_home, pane_env, now=100.0))
go.remember_access(access_home, dict(pane_env, CMUX_SOCKET_CAPABILITY='pass-live', CMUX_SURFACE_ID='S-new'), now=50.0)
go.remember_access(access_home, dict(pane_env, CMUX_SOCKET_CAPABILITY='pass-dead2', CMUX_SURFACE_ID='S-gone'), now=200.0)
kept = access_home / 'voice' / go.ACCESS_FILE
check('⑬ kept in a 0600 file, one entry a pane', kept.exists() and oct(kept.stat().st_mode & 0o777) == '0o600'
      and set(json.loads(kept.read_text())) == {'S-old', 'S-new', 'S-gone'}, kept.read_text() if kept.exists() else '')
check('⑬ the same pass again soon is not written again', not go.remember_access(access_home, pane_env, now=160.0))
lent_env = dict(outside)
lent = go.lend_access(access_home, lent_env)
check('⑬ outside cmux: the newest pass cmux takes is lent (refused ones dropped)', lent == 'S-new'
      and lent_env.get('CMUX_SOCKET_CAPABILITY') == 'pass-live'
      and set(json.loads(kept.read_text())) == {'S-new'}, (lent, kept.read_text()))
view = go.layout(lent_env)
check('⑬ and with it cmux answers: the keyboard\'s pane is found', bool(view) and view['active']['surface'] == 'A1', view)
inside = dict(outside, CMUX_SOCKET_CAPABILITY='its-own')
check('⑬ control: a process inside a pane keeps its own pass', go.lend_access(access_home, inside) is None
      and inside['CMUX_SOCKET_CAPABILITY'] == 'its-own')
real_hook_home = WORK / 'access-hook'
done = subprocess.run([sys.executable, '-m', 'harness.cli', '--home', str(real_hook_home), 'hook', 'session-start',
                       '--host', 'claude'], input=json.dumps({'session_id': 'h-1', 'cwd': str(WORK)}),
                      capture_output=True, text=True, timeout=60, cwd=str(WORK),
                      env=dict(os.environ, PYTHONPATH=str(ROOT), CMUX_SOCKET_CAPABILITY='pass-live',
                               CMUX_SURFACE_ID='S-hook', CMUX_BUNDLED_CLI_PATH=str(GUARD)))
hooked = real_hook_home / 'voice' / go.ACCESS_FILE
check('⑬ the real hook keeps the pane\'s pass', hooked.exists()
      and json.loads(hooked.read_text()).get('S-hook', {}).get('capability') == 'pass-live',
      done.stdout + done.stderr)

print('\n%d failed' % len(FAILED) if FAILED else '\nall passed')
sys.exit(1 if FAILED else 0)
