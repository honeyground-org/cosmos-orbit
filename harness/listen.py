"""Orbit's own listening: heard only when called, written down on this Mac, then a move or a message.

The user, 2026-12-03: "올빗 자체 듣기(STT)로 말하기·세션 고르기" (D29) and the two ways of calling it (D33): hold, heard
while the shortcut is held; listen, one press and heard until the words end (a quiet moment), stopped by itself.

    cosmos-orbit listen [--how hold|listen]      one turn: record, write down, act, say what was done
    cosmos-orbit voice listen hold|listen         how the shortcut listens (also said: "올빗 듣기 홀드로")
    cosmos-orbit voice hotkey on [--key K] | off | status     the shortcut itself (hotkey.py)

Nothing listens between calls. Recorded by ffmpeg from the default microphone, 16 kHz mono (what Whisper reads;
mlx-whisper needs ffmpeg itself), and written down by the STT engine chosen with `cosmos-orbit voice use whisper`
(voice_engines.py: on this Mac, nothing sent out). The recording is removed once it is written down. Measured
2026-12-03 on an M4 Pro: ffmpeg's ":default" input records from a cmux pane and from a launchd job alike.

Hold: recorded until the shortcut is let go (hotkey.py leaves a stop file; from a terminal, Enter). A press shorter
than HOLD_TAP is taken as a listen, so a tap is not lost. Listen: recorded until QUIET_END of quiet after the words,
or nothing heard in START_WAIT; a second press ends it at once. Either way at most MAX_SECONDS. Nothing heard (no
voice in the levels) is not sent to the engine at all: Whisper writes "시청해 주셔서 감사합니다" for a quiet room.

What was heard, in this order (as the prompt hook would take it, cli._voice_prompt):
  - Orbit's own switches: "올빗 음성 꺼", "보이스 탭으로", "올빗 듣기 홀드로" (voice.py), "코덱스 멈춰" (codex_voice.py);
  - a move: "루미 위젯으로", "옆 칸으로", "3번으로" (go.py), and the answer to a question it asked ("맞아", "2번");
  - anything else is typed into the pane the keyboard is in and sent, when that pane runs Claude Code or Codex (its
    own prompt hook still sees it). Another pane (a shell would run it) is not typed into; a pane holding the user's
    draft refuses the keys (typist.py, never --force). Then the words are left on the clipboard and Orbit says so.
What was done is said in a few words through Orbit's voice, unless that is turned off.
"""
import array
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave

RATE = 16000
STEP = 0.05                     # seconds of sound per level reading
HOWS = ('hold', 'listen', 'continuous', 'pinned', 'walkie')
SHORTCUT_HOWS = ('auto',) + HOWS        # auto: the press chooses (hotkey.Trigger); typed or called, it is listen
BUILT_IN_HOW = 'auto'
START_WAIT = 8.0                # listen: no words within this long ends it
QUIET_END = 1.2                 # listen: this long quiet after the words ends it
MIN_VOICE = 0.3                 # this much voice is words; a click or a breath is shorter
HOLD_TAP = 0.4                  # hold: let go sooner than this and it listens on as listen does
MAX_SECONDS = 60.0
FLOOR = 250                     # RMS of 16-bit samples below which it is quiet whatever the room
RATIO = 2.5                     # voice is this many times the quietest moment so far
CUES = {'start': '/System/Library/Sounds/Tink.aiff', 'stop': '/System/Library/Sounds/Pop.aiff'}
QUIET_WORDS = re.compile(r'^\s*(?:시청해\s*주셔서\s*감사합니다|구독과\s*좋아요|MBC\s*뉴스|감사합니다|thank\s*you(?:\s*for\s*watching)?)'
                         r'[.!。\s]*$', re.I)
AGENT_SCREEN = re.compile(r'OpenAI Codex|>_ Codex|Claude Code|⏵⏵|\? for shortcuts|esc to interrupt', re.I)
HANGUL = re.compile(r'[가-힣]')


def how_value(value):
    value = str(value or '').strip().lower()
    return {'tap': 'listen', '리슨': 'listen', '홀드': 'hold', '대화': 'continuous', '지속': 'continuous',
            '워키토키': 'walkie', '고정': 'pinned', 'conversation': 'continuous', '자동': 'auto'}.get(value, value) if value else None


def level(chunk):
    """The loudness of a chunk of 16-bit little-endian mono samples (root mean square)."""
    samples = array.array('h')
    samples.frombytes(bytes(chunk[:len(chunk) // 2 * 2]))
    if sys.byteorder == 'big':
        samples.byteswap()
    if not samples:
        return 0
    return int(math.sqrt(sum(s * s for s in samples) / len(samples)))


class Ear:
    """When a turn of listening ends, from one level reading per STEP. The room is the quietest moment so far (three
    readings averaged) and every reading is judged again against it, so words from the very first moment (the room
    not yet heard) count once a pause shows the room."""

    def __init__(self, how, quiet_end=QUIET_END):
        self.quiet_end = quiet_end
        self.how = how
        self.seconds = 0.0
        self.levels = []
        self.room = None
        self.voice = 0.0
        self.quiet = 0.0

    @property
    def heard(self):
        return self.voice >= MIN_VOICE

    def threshold(self):
        return max(FLOOR, (self.room or 0) * RATIO)

    def feed(self, value):
        """None to go on, else why it ends: 'quiet' (words, then quiet), 'nothing' (no words in time), 'limit'."""
        self.seconds += STEP
        self.levels.append(value)
        if len(self.levels) >= 3:
            average = sum(self.levels[-3:]) / 3.0
            self.room = average if self.room is None else min(self.room, average)
        line = self.threshold()
        self.voice = STEP * sum(1 for level_ in self.levels if level_ >= line)
        self.quiet = 0.0
        for level_ in reversed(self.levels):
            if level_ >= line:
                break
            self.quiet += STEP
        if self.seconds >= MAX_SECONDS:
            return 'limit'
        if self.how == 'listen':
            if self.heard and self.quiet >= self.quiet_end:
                return 'quiet'
            if not self.heard and self.seconds >= START_WAIT:
                return 'nothing'
        return None


def record(how, source, stopped=lambda: False, ear=None, started=None):
    """Read the source (byte chunks of STEP seconds) until the turn ends: (pcm, why, ear). why: 'quiet', 'nothing',
    'limit', 'let go' (hold), 'pressed again' (listen), 'cancelled', 'ended' (the source ran out). stopped() is read as
    events: only its turning true counts, so the tap a hold took as a listen does not also end that listen. What it
    returns says how, when it is the shortcut's stop file (hotkey.Trigger, timed on the keys): 'tap' (a hold becomes a
    listen), 'let go' (a hold ends now), 'cancel' (ends, nothing to be done); anything else true: a hold let go within
    HOLD_TAP of sound listens on, else it ends."""
    ear = ear or Ear(how)
    pcm = bytearray()
    was = False
    for chunk in source:
        if not pcm and started:
            started()
        pcm += chunk
        why = ear.feed(level(chunk))
        said = stopped()
        now = bool(said)
        event, was = now and not was, now
        said = said if isinstance(said, str) else ''
        if not why and event:
            if said == 'cancel':
                why = 'cancelled'
            elif ear.how == 'walkie':
                why = 'let go'
            elif said == 'tap' or (ear.how == 'hold' and said != 'let go' and ear.seconds < HOLD_TAP):
                ear.how = 'listen'                       # a tap: listened to until the words end
            elif ear.how == 'hold':
                why = 'let go'
            else:
                why = 'pressed again'
        if why:
            return bytes(pcm), why, ear
    return bytes(pcm), 'ended', ear


def _ffmpeg(environ=None):
    env = os.environ if environ is None else environ
    return shutil.which('ffmpeg', path=env.get('PATH')) or next(
        (p for p in ('/opt/homebrew/bin/ffmpeg', '/usr/local/bin/ffmpeg') if os.access(p, os.X_OK)), None)


def microphone(ffmpeg, device='default'):
    """Chunks of STEP seconds from the microphone, through ffmpeg, until the reader stops asking."""
    argv = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-f', 'avfoundation', '-i', ':' + device,
            '-ac', '1', '-ar', str(RATE), '-f', 's16le', '-']
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    size = int(RATE * STEP) * 2
    got = False
    try:
        while True:
            chunk = process.stdout.read(size)
            if not chunk:
                break
            got = True
            yield chunk
    finally:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
        if not got:
            said = (process.stderr.read() or b'').decode('utf-8', 'replace').strip()
            raise RuntimeError('the microphone gave nothing (ffmpeg: %s)' % (said[-300:] or 'no error output'))


def write_wav(path, pcm):
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(pcm)
    return Path(path)


def cue(name, play=None):
    """A short sound: the microphone is open (start) or closed (stop). Never waited for."""
    sound = CUES.get(name)
    if play is not None:
        return play(name)
    if os.environ.get('ORBIT_LISTEN_CUES') == 'off' or not sound or not os.path.exists(sound) or not shutil.which('afplay'):
        return None
    try:
        return subprocess.Popen(['afplay', sound], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True).pid
    except OSError:
        return None


def how_now(store):
    """How the shortcut listens: the voice section's 'listen' (voice listen auto|hold|listen|continuous), else auto."""
    from .continuity import read_settings
    section = (read_settings(store)[0] or {}).get('voice')
    section = section if isinstance(section, dict) else {}
    return how_value(section.get('listen')) if how_value(section.get('listen')) in SHORTCUT_HOWS else BUILT_IN_HOW


SAID_ENGINES = {'whisper': '위스퍼'}


def missing_line(error):
    """What is said when the listening engine's model is not on this Mac (voice_engines.ModelMissing)."""
    name = getattr(error, 'engine', None) or 'whisper'
    return ('받아쓰기 모델이 이 맥에 없어요. 터미널에서 코스모스 올빗 보이스 인스톨 %s를 다시 실행해 주세요.'
            % SAID_ENGINES.get(name, name))


def stop_file(home, pid=None):
    return Path(home) / 'voice' / ('listen.%d.stop' % (pid or os.getpid()))


def recording_file(home, pid=None):
    return Path(home) / 'voice' / ('listen.%d.rec' % (pid or os.getpid()))


def words_file(home, pid=None):
    return Path(home) / 'voice' / ('listen.%d.words' % (pid or os.getpid()))


def writing(home):
    """[(pid, how)] of the turns recorded and not yet handed on: their words are being written down, and are about to be
    typed into the pane the keyboard is in. Gone just before they are, so the request they make is no longer one."""
    return running(home, 'words')


def running(home, kind='rec'):
    """[(pid, how)] of the listenings recording now (their recording files, their processes alive)."""
    found = []
    for path in (Path(home) / 'voice').glob('listen.*.' + kind):
        try:
            pid = int(path.name.split('.')[1])
            os.kill(pid, 0)
            found.append((pid, path.read_text().strip()))
        except (OSError, ValueError, IndexError):
            continue
    return found


def stop_all(home, why='stop'):
    """Ask every listening recording now to end (`cosmos-orbit listen --stop`, "그만 들어"): how many were asked.
    why is the stop word: stop sends what was heard, cancel drops it."""
    asked = 0
    for pid, _ in running(home):
        stop_file(home, pid).write_text(why)
        asked += 1
    return asked


def end_all(home, why='cancel', wait=3.0):
    """Every listening ended, nothing sent (the shortcut turned off, the listening engine removed), waiting up to
    wait seconds for their microphones to close: {'listening_ended': asked} and the pids still running, if any."""
    asked = stop_all(home, why)
    deadline = time.monotonic() + (wait if asked else 0)
    left = running(home)
    while left and time.monotonic() < deadline:
        time.sleep(.1)
        left = running(home)
    result = {'listening_ended': asked}
    if left:
        result['still_listening'] = [pid for pid, _ in left]
    return result


def start_detached(home, how='continuous', environ=None):
    """`cosmos-orbit listen --how HOW` away from the caller (said or typed: "올빗 대화 모드 켜"): its pid, or None when one
    already records in that way."""
    if any(h == how for _, h in running(home)):
        return None
    from .service import _program
    program, extra = _program()
    log = Path(home) / 'logs' / 'listen.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ if environ is None else environ, **extra)
    for name in ('CMUX_SURFACE_ID', 'CMUX_PANEL_ID'):     # the keyboard's pane, not the pane that asked, is "here"
        env.pop(name, None)
    with open(str(log), 'ab') as out:
        return subprocess.Popen(list(program) + ['--home', str(home), 'listen', '--how', how, '--from-hotkey'],
                                stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True,
                                env=env).pid


def foreground_process(tty, run, env):
    """The foreground process group leader on the cmux terminal (macOS ps)."""
    if not tty or not re.fullmatch(r'(?:/dev/)?tty[\w.-]+', tty):
        return None, None
    code, output = run(['/bin/ps', '-t', os.path.basename(tty), '-o', 'pid=,tpgid=,comm='], env)
    if code == 0:
        for row in output.splitlines():
            fields = row.split(None, 2)
            if len(fields) == 3 and fields[0] == fields[1]:
                return os.path.basename(fields[2]).lstrip('-'), fields[0]
    return None, None


def agent_of(store, surface, screen):
    """'claude', 'codex' or 'agent' when the pane runs one (Orbit's own record of the pane, else its screen), else None."""
    if store is not None and surface:
        try:
            row = store.db.execute('SELECT host FROM terminals WHERE lower(target)=lower(?) ORDER BY at DESC LIMIT 1',
                                   (surface,)).fetchone()
            if row and row[0] in ('claude', 'codex'):
                return row[0]
        except Exception:  # noqa: BLE001 - the screen still tells
            pass
    lines = [line for line in str(screen or '').splitlines() if line.strip()]
    return 'agent' if AGENT_SCREEN.search('\n'.join(lines[:6] + lines[-8:])) else None


def clipboard(text, run=None):
    try:
        if run is not None:
            return run(['pbcopy'], text) == 0
        done = subprocess.run(['pbcopy'], input=text, text=True, capture_output=True, timeout=5)
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _speaker(store, environ):
    from . import voice

    def speak(text):
        try:
            if voice.effective(store, None, environ)['setting'] == 'off':
                return None
            return voice.announce(store, text, None, environ, force=True)
        except Exception:  # noqa: BLE001 - what was done still stands
            return None
    return speak


LAST_SESSION = 'voice.last_selected_session'


def session_at(store, view, surface, env, run):
    from . import go
    _, terminal = go.place(view, surface)
    if not terminal:
        return None
    execute = run or go._run
    tty = terminal.get('tty')
    foreground, pid = foreground_process(tty, execute, env)
    if foreground in ('codex', 'claude'):
        kind = foreground
    elif foreground in (None, 'node', 'bun'):
        code, screen = execute([view['cli'], 'read-screen', '--surface', surface, '--lines', '40'], env)
        kind = agent_of(store, surface, screen if code == 0 else '')
    else:
        kind = None
    if kind:
        return {'surface': surface, 'kind': kind, 'tty': tty, 'pid': pid}


def selected_session(store, env, run=None, view=None):
    from . import go
    view = view or go.layout(env, run)
    surface = ((view or {}).get('active') or {}).get('surface')
    current = session_at(store, view, surface, env, run)
    if current:
        store.preference(LAST_SESSION, json.dumps(current))
        return current
    saved = store.preference(LAST_SESSION)
    return json.loads(saved) if saved else {}


def watch_selection(home, environ):
    """Remember manual pane/workspace changes even when nobody is dictating."""
    from . import go
    from .store import Store
    store = Store(home)
    while True:
        env = dict(environ)
        try:
            go.lend_access(home, env)
            cli = go.cli(env)
            if cli:
                args = [cli, 'events', '--no-heartbeat']
                for name in ('surface.focused', 'surface.selected', 'pane.focused', 'workspace.selected', 'window.keyed'):
                    args.extend(['--name', name])
                with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      text=True) as events:
                    for line in events.stdout:
                        event = json.loads(line)
                        if event.get('type') not in ('ack', 'event'):
                            continue
                        view = go.layout(env)
                        if not view:
                            continue
                        surface = event.get('surface_id')
                        if not surface and event.get('name') == 'workspace.selected':
                            workspace = next((w for w in view['workspaces'] if w['id'] == event.get('workspace_id')), {})
                            surface = next((t['id'] for t in workspace.get('terminals', []) if t['focused']), None)
                        if surface:
                            session = session_at(store, view, surface, env, None)
                            if session:
                                store.preference(LAST_SESSION, json.dumps(session))
                        else:
                            selected_session(store, env, view=view)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print('voice selection: %s' % error, file=sys.stderr, flush=True)
        time.sleep(5)


def act(store, text, environ=None, run=None, speak=None, typer=None, copy=None, spawn=None, selected=None):
    """What was heard, done (see the module's text): {'did': 'switch'|'codex'|'move'|'sent'|'kept'|'nothing',
    'said': the words said aloud, 'reason': what Orbit did, 'pane'?}."""
    from . import codex_voice, go, voice
    env = dict(os.environ if environ is None else environ)
    speak = speak or _speaker(store, env)
    text = ' '.join(str(text or '').split())
    if not text:
        line = '아무 말도 못 들었어요.'
        speak(line)
        return {'did': 'nothing', 'said': line, 'reason': 'Orbit: nothing heard.'}
    view = go.layout(env, run)
    active = ((view or {}).get('active') or {}).get('surface')
    if active and not (env.get('CMUX_SURFACE_ID') or env.get('CMUX_PANEL_ID')):
        env['CMUX_SURFACE_ID'] = active                # the keyboard's pane stands where a prompt would come from
    payload = {'prompt': text, 'cwd': os.getcwd(), 'session_id': None, 'hook_event_name': 'UserPromptSubmit'}
    said = []

    def tell(line):
        said.append(line)
        return speak(line)
    done = voice.on_prompt(store, payload, speak=tell)
    if done:
        return {'did': 'switch', 'said': ' '.join(said), 'reason': done.get('reason')}
    done = codex_voice.on_prompt(store, payload, None, environ=env, run=run, speak=tell, spawn=spawn)
    if done:
        return {'did': 'codex', 'said': ' '.join(said), 'reason': done.get('reason')}
    done = go.on_prompt(store, payload, None, environ=env, run=run, speak=tell)
    if done:
        return {'did': 'move', 'said': ' '.join(said), 'reason': done.get('reason')}
    return deliver(store, text, env, view, selected, run, speak, typer, copy)


def deliver(store, text, env, view, selected, run, speak, typer, copy):
    from . import go, typist
    selected = selected_session(store, env, run, view) if selected is None else selected
    active = selected.get('surface')
    # A known foreground process in the same tty still owns the conversation even
    # when the TUI hides the prompt, cursor, or banner while it works.
    workspace, terminal = go.place(view, active)
    if selected.get('pid') and terminal and terminal.get('tty') == selected.get('tty'):
        command, pid = foreground_process(terminal['tty'], run or go._run, env)
        session = selected if pid == selected['pid'] and command in ('codex', 'claude', 'node', 'bun') else None
    else:
        session = session_at(store, view, active, env, run)
    if not session or session != selected:
        return _kept(text, '전달할 작업 세션을 찾지 못했어요.', 'selected session unavailable', speak, copy, run)
    name = go.label(workspace, terminal)
    kind = session['kind']
    target = {'cli': view['cli'], 'kind': 'cmux', 'target': active}
    _handed_on(store.home)
    try:
        if typer:
            typer(target, [('text', text), ('key', 'enter')])
        else:
            # One cmux request: a refusal leaves the prompt untouched.
            paste = [view['cli'], 'paste', '--surface', active, '--submit', '--', text]
            result = subprocess.run(paste, env=env, capture_output=True, text=True, timeout=15)
            if result.returncode:
                detail = (result.stderr or result.stdout).strip()
                if 'unknown command' in detail.lower():
                    typist.run(target, [('text', text), ('key', 'enter')])
                else:
                    raise RuntimeError(detail)
    except (RuntimeError, subprocess.SubprocessError, OSError) as error:
        detail = str(error).lower()
        if any(word in detail for word in ('draft', 'holds text', 'dialog', 'permission prompt', 'no prompt', 'not focused', 'no cursor')):
            argv = [view['cli'], 'agent', 'message', active, '--from', 'Orbit', '--', text]
            code, _ = (run or go._run)(argv, env)
            if code == 0:
                line = '작업 세션의 메시지함에 보냈어요.'
                speak(line)
                return {'did': 'queued', 'said': line, 'pane': active, 'kind': kind,
                        'reason': 'cmux accepted the message for ' + name}
        return _kept(text, '보내지 못했어요.', '%s refused the message: %s' % (name, error), speak, copy, run, active)
    line = '보냈어요.'
    speak(line)
    return {'did': 'sent', 'said': line, 'pane': active, 'kind': kind,
            'reason': 'Orbit: typed what was heard into %s and sent it.' % name}


def _kept(text, line, why, speak, copy, run, pane=None):
    kept = (copy or (lambda words: clipboard(words, run)))(text)
    line += ' 받아 적은 말은 클립보드에 있어요.' if kept else ''
    speak(line)
    result = {'did': 'kept', 'said': line, 'reason': 'Orbit: not sent (%s); %s' % (
        why, 'the words are on the clipboard' if kept else 'the clipboard could not be written')}
    if pane:
        result['pane'] = pane
    return result


def turn(store, *given, **named):
    """One call: record (how: hold, listen; None: the setting), write down, act. A dict of what happened (_turn)."""
    try:
        return _turn(store, *given, **named)
    finally:
        _handed_on(store.home)


def _handed_on(home):
    try:
        words_file(home).unlink()
    except OSError:
        pass


def _turn(store, how=None, environ=None, source=None, stopped=None, transcriber=None, run=None, speak=None,
          typer=None, copy=None, play=None, korean=True, spawn=None):
    from . import voice_engines
    env = os.environ if environ is None else environ
    home = Path(store.home)
    try:
        from .go import lend_access
        lend_access(home, env)                          # a login item outside cmux: a pane's pass (go.py)
    except Exception:  # noqa: BLE001 - without it the words still go to the clipboard
        pass
    how = how_value(how) or how_now(store)
    if how == 'auto':
        how = 'listen'                                  # called, not pressed: nothing to time a tap by
    if how not in HOWS:
        raise ValueError('How to listen is hold, listen, continuous, pinned or walkie')
    speak = speak or _speaker(store, env)
    engine = None
    if transcriber is None:
        engine = voice_engines.runner(store, 'stt')
        if not engine:
            line = '받아쓰기 엔진이 없어요. 터미널에서 코스모스 올빗 보이스 인스톨 위스퍼를 실행해 주세요.'
            speak(line)
            return {'did': 'no engine', 'said': line, 'reason': 'No STT engine chosen and ready: cosmos-orbit voice '
                                                              'install whisper (it is chosen once installed)'}

        made_up = {}

        def transcriber(path):
            made_up.pop('dropped', None)
            return voice_engines.transcribe(engine, path, korean, where=path.parent, details=made_up)
    else:
        made_up = {}
    (home / 'voice').mkdir(parents=True, exist_ok=True)
    stop, marker = stop_file(home), recording_file(home)
    if stopped is None:
        def stopped():                                  # one stop file is one event: read, then gone
            if not stop.exists():
                return False
            try:
                said = stop.read_text().strip()
            except OSError:
                said = ''
            try:
                stop.unlink()
            except OSError:
                pass
            return said or True
    if source is None:
        ffmpeg = _ffmpeg(env)
        if not ffmpeg:
            line = '녹음하려면 ffmpeg가 필요해요.'
            speak(line)
            return {'did': 'no recorder', 'said': line, 'reason': 'ffmpeg is needed to record (brew install ffmpeg)'}
        source = microphone(ffmpeg)
    marker.write_text(how)
    if how in ('continuous', 'pinned'):
        try:
            with voice_engines.conversation_transcriber(engine, korean, transcriber) as recognize:
                return converse(store, env, source, stopped, recognize, speak, typer, copy, play, spawn, run, mode=how)
        finally:
            for path in (marker, stop):
                try:
                    path.unlink()
                except OSError:
                    pass
    selected = selected_session(store, env, run)
    try:
        pcm, why, ear = record(how, source, stopped, started=lambda: cue('start', play))
    except RuntimeError as error:
        line = '마이크를 열지 못했어요.'
        speak(line)
        return {'did': 'no microphone', 'said': line, 'reason': str(error)}
    finally:
        for path in (marker, stop):
            try:
                path.unlink()
            except OSError:
                pass
    result = {'how': how, 'ended': why, 'seconds': round(ear.seconds, 2), 'voice_seconds': round(ear.voice, 2)}
    if why == 'cancelled':                              # a double tap: the conversation that follows speaks for it
        return dict(result, did='cancelled', reason='Orbit: cancelled by a second press (a double tap starts the '
                                                    'conversation); nothing written down or sent.')
    if ear.heard:
        words_file(home).write_text(how)
    cue('stop', play)
    if not ear.heard:
        return dict(result, **act(store, '', env, run, speak, typer, copy, spawn))
    folder = Path(tempfile.mkdtemp(prefix='listen.', dir=str(home / 'voice')))
    try:
        heard = transcriber(write_wav(folder / 'heard.wav', pcm))
    except voice_engines.ModelMissing as error:         # offline, its model gone: never fetched in the middle
        line = missing_line(error)
        speak(line)
        return dict(result, did='no model', said=line, reason=str(error))
    except RuntimeError as error:
        line = '받아 적지 못했어요.'
        speak(line)
        return dict(result, did='not written', said=line, reason=str(error))
    finally:
        shutil.rmtree(str(folder), ignore_errors=True)
    heard = ' '.join(str(heard or '').split())
    if made_up.get('dropped'):
        result['dropped'] = made_up['dropped']          # every word below the engine's floor: made up from a noise
    if QUIET_WORDS.match(heard) and ear.voice < 1.5:
        result['dropped'] = heard                       # what Whisper writes for a short noise, not words
        heard = ''
    result['heard'] = heard
    return dict(result, **act(store, heard, env, run, speak, typer, copy, spawn, selected))


TAIL = 0.4                      # continuous: after Orbit stops speaking, this long is still not listened to


def converse(store, environ, source, stopped, transcriber, speak, typer=None, copy=None, play=None, spawn=None,
             run=None, speaking=None, mode='continuous'):
    """Continuous: one microphone open until stopped (a second press, `listen --stop`, "그만 들어", Enter or Ctrl-C in
    a terminal). Each stretch of words, ended by QUIET_END of quiet, is written down and done like one turn, on a
    worker so the microphone is read on meanwhile. While Orbit speaks (its speakers' pid files, voice.speaking) and
    TAIL after, what is heard is dropped: its own words and answers read aloud are not taken as yours."""
    import queue
    import threading
    from . import go, voice, voice_engines
    from .store import Store
    home = Path(store.home)
    speaking = speaking or (lambda: voice.speaking(home))
    pinned = None
    if mode == 'pinned':
        view = go.layout(environ, run)
        pinned = selected_session(store, environ, run, view)
        if not pinned or session_at(store, view, pinned['surface'], environ, run) != pinned:
            line = '먼저 코덱스나 클로드 세션을 선택해 주세요.'
            speak(line)
            return {'how': mode, 'did': 'no session', 'said': line, 'turns': []}
    jobs, done = queue.Queue(), []
    ended, broken = threading.Event(), threading.Event()

    def feedback(line):
        if line not in ('보냈어요.', '작업 세션의 메시지함에 보냈어요.'):
            speak(line)

    def enqueue():
        jobs.put((bytes(pcm), selected, time.monotonic()))

    pending = {}

    def worker():
        nonlocal pinned, mode
        own = Store(home)                               # the store's connection stays in its own thread
        try:
            while True:
                job = jobs.get()
                if job is None:
                    return
                pcm, selected, queued_at = job
                started = time.monotonic()
                try:
                    heard = ' '.join(str(transcriber(write_wav(_slot(home) / 'heard.wav', pcm)) or '').split())
                except voice_engines.ModelMissing as error:  # every turn would fail the same way: said once, ended
                    line = missing_line(error)
                    done.append({'did': 'no model', 'said': line, 'reason': str(error)})
                    broken.set()
                    speak(line)
                    return
                except RuntimeError as error:
                    done.append({'did': 'not written', 'reason': str(error)})
                    continue
                finally:
                    shutil.rmtree(str(_slot(home)), ignore_errors=True)
                recognized_at = time.monotonic()
                if not heard or QUIET_WORDS.match(heard):
                    done.append({'did': 'dropped', 'heard': heard})
                    continue
                command = re.sub(r'[\s,.!?。]+', '', heard)
                if command in ('올빗말로전송', '올빗자동전송'):
                    own.preference('voice.explicit_send', 'on' if command == '올빗말로전송' else 'off')
                    speak('전송이라고 말하면 보낼게요.' if command == '올빗말로전송' else '자동 전송으로 바꿨어요.')
                    continue
                if voice.converse_control(heard) == 'stop':
                    ended.set()
                    done.append({'did': 'stop', 'heard': heard})
                    return
                requested = voice.listen_control(heard)
                if requested:
                    if requested == 'pinned':
                        view = go.layout(environ, run)
                        if not selected or session_at(own, view, selected['surface'], environ, run) != selected:
                            speak('고정할 세션을 찾지 못했어요.')
                            done.append({'did': 'no session', 'heard': heard})
                            continue
                    voice.set_listen(own, requested)
                    mode = requested
                    pinned = selected if requested == 'pinned' else None
                    done.append({'did': 'switch', 'listen': requested, 'heard': heard})
                    if requested == 'pinned':
                        speak('선택한 세션에 고정했어요.')
                    elif requested == 'continuous':
                        speak('이제 선택한 세션을 따라갈게요.')
                    else:
                        speak(voice.SAID_ON_LISTEN[requested])
                        ended.set()
                        return
                    continue
                destination = pinned or selected or {}
                key = (destination.get('surface'), destination.get('pid'), destination.get('kind'))
                if own.preference('voice.explicit_send') == 'on' or key in pending:
                    if command in ('올빗취소', '올빗전송취소'):
                        pending.pop(key, None)
                        speak('받아쓰기를 취소했어요.')
                        continue
                    send = re.search(r'(?:^|[\s,.!?。])(?:올빗|올빛|올비트|오르빗)[\s,.]*(?:전송|보내\s*줘)[.!?。\s]*$', heard)
                    standalone = command in ('전송', '보내줘')
                    if send:
                        part = heard[:send.start()].strip()
                    else:
                        part = '' if standalone else heard
                    if part:
                        pending.setdefault(key, []).append(part)
                    if not (send or standalone):
                        continue
                    heard = ' '.join(pending.pop(key, []))
                    if not heard:
                        speak('이 세션에 보낼 내용이 없어요.')
                        continue
                    outcome = deliver(own, heard, environ, go.layout(environ, run), destination, run, feedback, typer, copy)
                elif pinned:
                    outcome = deliver(own, heard, environ, go.layout(environ, run), pinned, run, feedback, typer, copy)
                else:
                    outcome = act(own, heard, environ, run, feedback, typer, copy, spawn, selected)
                done.append(dict(outcome, heard=heard, queue_ms=round(1000 * (started - queued_at)),
                                 stt_ms=round(1000 * (recognized_at - started)),
                                 delivery_ms=round(1000 * (time.monotonic() - recognized_at))))
        finally:
            own.close()
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    ear, pcm, quiet_left, why, checked, busy = Ear('listen', quiet_end=1.8), bytearray(), 0.0, 'ended', 0, False
    cue('start', play)
    if pinned:
        speak('세션을 고정했어요.')
    was = False
    try:
        for chunk in source:
            stop_reason = stopped()
            now = bool(stop_reason)
            if now and not was:
                if ear.heard and stop_reason != 'cancel':
                    enqueue()
                why = 'stopped'
                break
            was = now
            if ended.is_set():
                why = 'said stop'
                break
            if broken.is_set():
                why = 'no model'
                break
            checked += 1
            if checked % 4 == 1:                        # five times a second is enough to hear Orbit start talking
                busy = speaking()
            if busy:
                if ear.heard:
                    enqueue()
                ear, pcm, quiet_left = Ear('listen', quiet_end=1.8), bytearray(), TAIL
                continue
            if quiet_left > 0:
                quiet_left -= STEP
                continue
            pcm += chunk
            was_heard = ear.heard
            end = ear.feed(level(chunk))
            if ear.heard and not was_heard:
                selected = selected_session(store, environ, run)
            if end == 'nothing':                         # a quiet room: start again, nothing said
                ear, pcm = Ear('listen', quiet_end=1.8), bytearray()
            elif end in ('quiet', 'limit'):
                if ear.heard:
                    enqueue()
                ear, pcm = Ear('listen', quiet_end=1.8), bytearray()
    except KeyboardInterrupt:
        why = 'stopped'
    jobs.put(None)
    thread.join()
    if pending:
        remaining = '\n\n'.join(' '.join(parts) for parts in pending.values())
        if (copy or clipboard)(remaining):
            speak('보내지 않은 내용은 클립보드에 보관했어요.')
    if ended.is_set():
        why = 'said stop'
    elif broken.is_set():
        why = 'no model'
    cue('stop', play)
    if why != 'said stop':
        speak('대화 모드를 껐어요.')
    else:
        speak('대화 모드를 끌게요.')
    return {'how': mode, 'ended': why, 'turns': done, 'did': 'conversation'}


def _slot(home):
    path = Path(home) / 'voice' / ('listen.%d.turn' % os.getpid())
    path.mkdir(parents=True, exist_ok=True)
    return path


def from_terminal_stop(stream=None):
    """For `cosmos-orbit listen --how hold` typed in a terminal: held until Enter."""
    import select
    stream = stream or sys.stdin
    if not hasattr(stream, 'isatty') or not stream.isatty():
        return lambda: False

    def pressed():
        ready, _, _ = select.select([stream], [], [], 0)
        if ready:
            stream.readline()
            return True
        return False
    return pressed
