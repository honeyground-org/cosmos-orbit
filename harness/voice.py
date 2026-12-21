"""Events said aloud, one line each: a session is done, waits for your answer, or stopped by an error; a move.

The user, 2026-12-03: "응답을 TTS로 해서 말로 들을 수 있도록 하는 기능은 없을까? 이것을 올빗에 넣고 싶어.", then "이것은
올빗을 설치해서 사용을 하면 바로 tts까지 자동으로 되어야 하는 기능이야.", then "듣는 것은 훅에서 이벤트가 있을때 음성 모드가
되어 있느냐가 중요한거 같아. 따라서 /voice 모드를 해 놓는다고 하면 바로 올빗의 음성 모드가 온이 되어 음성으로 듣게 될 수 있으면
될거 같아." Nothing to turn on in Orbit: it speaks while Claude Code's /voice is on, read when each event happens
(claude_voice), so turning /voice on or off is heard from the next event in every session; /voice off, or never
turned on, says nothing. That is the switch "auto", built in: "cosmos-orbit voice on|off" (a session, ORBIT_VOICE,
--global) overrides it, "voice auto" follows /voice again ("voice reset" removes a scope's own setting), and a prompt
that only says so ("올빗 음성 꺼/켜/자동") sets it for every session. The switch decides only what you hear, at each
event (the user: "음성을 말하는 것과 듣는 것은 다르잖아"): what you say is written by /voice under its own setting, which
Orbit changes only when you ask it to (the user, 2026-12-03: "Claude Code /voice의 hold/tap도 -> 말로 바꿀수 있도록
해줘"): a prompt that only says "보이스 탭으로", "보이스 홀드로", "클로드 보이스 꺼/켜" (or `cosmos-orbit voice claude
tap|hold|off|on`) writes what Claude Code's own "/voice tap|hold|off" writes to the user's settings, every other key
kept, in one atomic replace; every running Claude Code takes it at the next key press (its settings watcher reloads
the file), and a project's or a policy's voice setting that overrides it is said. At the end of a turn (the Stop hook, when Orbit lets the turn end):
  - the session you are looking at (in cmux: the pane the keyboard is in; outside cmux, always) says it is done and
    its conclusion, or, when the answer ends with a question to you, the question (headline); code, tables, links
    and paths are never read;
  - any other session says one line: "<its workspace> 세션이 끝났어요" or "… 답을 기다려요. <the question>" (the pane's
    title too when its workspace has several, "옆 칸의 …" for another pane of the workspace you are in) — the name to
    say to move there (go.py);
  - one voice at a time: speakers queue on one lock, so sessions that finish together are heard one after another;
  - a voice conversation (Codex's /voice, the ChatGPT or Codex desktop app's) has no end: its turns end at every pause
    and its own voice says each answer (the user, 2026-12-21: "끝점을 사실상 알 수 없는 구조잖아"), so a Codex turn that ends
    inside one says nothing, and any other reading waits until it ends and is heard then, however long it runs (the
    user: "대화가 끝날 때까지 기다리는 게 좋을 것 같아"); it ends when it closes or its transcript goes quiet for
    codex_voice.FRESH (codex_voice.conversations: what Codex writes where one opens and closes);
  - new input in a session stops what that session was reading, and "cosmos-orbit voice stop" stops everything.
Spoken only from the host's own hook process (cli.py "hook"), never from attach.handle called in-process, so a test
run says nothing. A "claude -p" run and a "codex exec" run say nothing: nobody is listening. A session's scope
(default), ORBIT_VOICE for a terminal, or --global; the voice and the number of sentences are global (settings.json
"voice"). A Korean answer uses a Korean voice (Yuna when installed, else the first ko_KR voice by its full name: the
bare "Eddy" is the English one and reads Korean as nothing, measured 2026-12-03). The engine is macOS say, else
espeak-ng or espeak (ORBIT_VOICE_ENGINE names another); with none the feature says so and stays silent.

Bluetooth earphones (the user, 2026-12-03: "음성의 경우 명령을 블루투스 이어폰을 사용하는 경우도 잘 동작이 되어야 해."; the
devices are read in audio.py):
  - an earphone that has been quiet loses the first words while it wakes: a reading heard on one starts with
    LEAD_MS of silence (macOS say's [[slnc]], measured to add 0.6 s with Yuna and read nothing out);
  - an earphone taken out or disconnected moves the sound to the speakers: a reading that started on it stops, and one
    queued for it is dropped, so an answer meant for the ear is not read out to the room;
  - a microphone opening (the user starting a command with /voice or dictation, which also switches the earphone to
    its call profile) stops the reading, and a queued one waits until it closes (WAIT_FOR_MIC at most);
  - a reading that has not ended in its time (say stuck on a device that went away) is stopped, so it cannot hold the
    one-voice lock and silence every session after it.
"""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time

from . import audio

SECTION = 'voice'
ENV = 'ORBIT_VOICE'
SESSION_KEY = 'voice_session:'
BUILT_IN = {'mode': 'auto', 'sentences': 3}     # auto: said while Claude Code's /voice is on; unset /voice: silent
MODES = ('on', 'off', 'auto')
CLAUDE_VOICE = 'claude /voice'
CLAUDE_MODES = ('hold', 'tap')                  # Claude Code 2.1.335 settings.voice.mode; hold when unset
POLICY_FILES = (Path('/Library/Application Support/ClaudeCode/managed-settings.json'),
                Path('/etc/claude-code/managed-settings.json'))
MAX_CHARS = 400
KOREAN_VOICE = 'Yuna'
HANGUL = re.compile(r'[가-힣]')
ENGINES = ('say', 'espeak-ng', 'espeak')
LEAD_MS = 700                   # a quiet Bluetooth earphone wakes in about this long; the words start after it
WAIT_FOR_MIC = 60               # seconds a queued reading waits for a microphone someone opened to close
POLL = 0.2                      # how often a reading looks at the earphone and the microphone
CONVERSATION_POLL = 1.0         # how often a queued reading looks for a voice conversation going on (reads transcripts)


def mode_value(value):
    value = str(value or '').strip().lower()
    return value if value in MODES else None


def sentences_value(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= 20 else None


def engine(environ=None):
    env = os.environ if environ is None else environ
    chosen = env.get('ORBIT_VOICE_ENGINE')
    if chosen:
        return chosen if os.access(chosen, os.X_OK) else None
    for name in ENGINES:
        path = shutil.which(name)
        if path:
            return path
    return None


def _voice_setting(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    section = data.get('voice')
    value = section.get('enabled') if isinstance(section, dict) else None
    if value is None:
        value = data.get('voiceEnabled')
    return value if isinstance(value, bool) else None


def _voice_mode(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    section = data.get('voice') if isinstance(data, dict) else None
    value = section.get('mode') if isinstance(section, dict) else None
    return value if value in CLAUDE_MODES else None


def claude_settings_file(environ=None):
    env = os.environ if environ is None else environ
    return Path(env.get('CLAUDE_CONFIG_DIR') or Path(env.get('HOME') or Path.home()) / '.claude').expanduser() \
        / 'settings.json'


def claude_voice_mode(environ=None, cwd=None):
    """Claude Code's hold or tap as it reads it (settings.voice.mode, "hold" when unset): (mode, the file that said
    so or None). A managed policy wins, then the project's settings.local.json, its settings.json, the user's."""
    env = os.environ if environ is None else environ
    project = env.get('CLAUDE_PROJECT_DIR') or cwd
    places = list(POLICY_FILES)
    if project:
        places += [Path(project) / '.claude' / name for name in ('settings.local.json', 'settings.json')]
    for path in places + [claude_settings_file(env)]:
        value = _voice_mode(path)
        if value:
            return value, str(path)
    return 'hold', None


def claude_voice(environ=None, cwd=None):
    """Claude Code's /voice as Claude Code reads it: (True, False or None, the file that said so).

    /voice writes the user's settings (Claude Code 2.1.335, read from its code: on writes {"voiceEnabled": true,
    "voice": {"enabled": true, "mode": "hold"|"tap"}}, off writes both false) and reads voice.enabled, else
    voiceEnabled. A project's .claude/settings.local.json, then .claude/settings.json, overrides the user's (/voice
    then answers "turned on/off by … in this project"), and a managed policy that turns it off wins. Read again at
    every event, so a /voice turned on or off is heard from the next one."""
    env = os.environ if environ is None else environ
    for path in POLICY_FILES:
        if _voice_setting(path) is False:
            return False, str(path)
    project = env.get('CLAUDE_PROJECT_DIR') or cwd
    places = [Path(project) / '.claude' / name for name in ('settings.local.json', 'settings.json')] if project else []
    for path in places + [claude_settings_file(env)]:
        value = _voice_setting(path)
        if value is not None:
            return value, str(path)
    return None, None


def effective(store, session=None, environ=None, data=None, cwd=None):
    """Whether events are said here, where that comes from (a session's own, ORBIT_VOICE, Orbit's --global, Claude
    Code's /voice, built in), the voice, the sentences and the engine."""
    env = os.environ if environ is None else environ
    if data is None:
        from .continuity import read_settings
        data = read_settings(store)[0]
    section = (data or {}).get(SECTION)
    section = section if isinstance(section, dict) else {}
    own = mode_value(store.preference(SESSION_KEY + session)) if session else None
    heard, said_by = claude_voice(env, cwd)
    for setting, set_by in ((own, 'session'), (mode_value(env.get(ENV)), 'environment'),
                            (mode_value(section.get('mode')), 'global'), (BUILT_IN['mode'], 'built-in')):
        if setting:
            break
    value, source = setting, set_by
    if setting == 'auto':                               # follow /voice; never turned on (or no Claude Code): silent
        value = 'on' if heard else 'off'
        source = CLAUDE_VOICE if heard is not None else set_by
    from .voice_engines import selected
    return {'mode': value, 'mode_source': source, 'setting': setting, 'setting_source': set_by,
            'claude_voice': {True: 'on', False: 'off'}.get(heard, 'unset'), 'claude_voice_file': said_by,
            'claude_voice_mode': claude_voice_mode(env, cwd)[0],
            'tts': selected(section, 'tts'), 'stt': selected(section, 'stt'),
            'voice': str(section.get('voice') or '').strip() or None,
            'sentences': sentences_value(section.get('sentences')) or BUILT_IN['sentences'], 'engine': engine(env)}


def _tts(store):
    """The chosen speech engine ready to run (voice_engines.runner), or None for say. Never raises in a hook."""
    try:
        from .voice_engines import runner
        return runner(store, 'tts')
    except Exception:  # noqa: BLE001 - a broken engine entry is read by say, not silence
        return None


FENCE = re.compile(r'\x60\x60\x60.*?(?:\x60\x60\x60|$)', re.S)
LINK = re.compile(r'\[([^\]]+)\]\([^)]*\)')
URL = re.compile(r'https?://\S+')
PATH = re.compile(r'(?<![\w.])(?:~|\.{1,2})?/[\w.@%+-]+(?:/[\w.@%+-]+)+/?|(?<![\w/])[\w.-]+/[\w.-]+(?:/[\w.-]+)+')
INLINE = re.compile(r'\x60([^\x60]*)\x60')


def clean(text, sentences=BUILT_IN['sentences'], limit=MAX_CHARS):
    """The words worth hearing at the start of an answer: no code blocks, tables, links, paths or markup; the first
    \`sentences\` sentences (each line of a list counts as one), at most \`limit\` characters."""
    text = FENCE.sub('\n', str(text or ''))
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('|') or re.fullmatch(r'[-=*_|:\s]+', line):
            continue
        lines.append(re.sub(r'^(#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)', '', line))
    text = '\n'.join(lines)
    text = LINK.sub(r'\1', text)
    text = URL.sub(' ', text)
    text = INLINE.sub(lambda m: m.group(1) if len(m.group(1)) <= 40 and not PATH.search(m.group(1)) else ' ', text)
    text = PATH.sub(' ', text)
    text = re.sub(r'\*{1,3}|~~|<br\s*/?>', '', text)
    parts = []
    for line in text.splitlines():
        for piece in re.split(r'(?<=[.!?。])\s+', line):
            piece = ' '.join(piece.split()).strip(' :;,·-')
            if re.search(r'[0-9A-Za-z가-힣]', piece):
                parts.append(piece)
    out = ' '.join(parts[:sentences])
    if len(out) > limit:
        out = out[:limit].rsplit(' ', 1)[0] + '…'
    return out


def _short(title, limit=24):
    title = ' '.join(str(title or '').split())
    if len(title) <= limit:
        return title
    cut = title[:limit].rsplit(' ', 1)[0]
    return cut if len(cut) >= limit // 2 else title[:limit]


def where(environ=None, run=None, cwd=None):
    """{'focused': bool, 'label': the words naming this session to someone looking elsewhere}. Outside cmux every
    answer is the one you are looking at; in cmux only the pane the keyboard is in (cmux tree: active)."""
    from . import go
    env = os.environ if environ is None else environ
    folder = os.path.basename(str(cwd or '').rstrip('/')) or None
    if not (env.get('CMUX_SURFACE_ID') or env.get('CMUX_PANEL_ID')):
        return {'focused': True, 'label': folder}          # not in a cmux pane: the only screen there is
    view = go.layout(env, run)
    if not view:
        return {'focused': True, 'label': folder}
    mine = (view.get('caller') or {}).get('surface')
    active = (view.get('active') or {}).get('surface')
    if mine and active and mine.upper() == active.upper():
        return {'focused': True, 'label': None}
    workspace, terminal = go.place(view, mine)
    if not workspace:                                  # this pane is not found: never read in full by default
        return {'focused': False, 'label': folder}
    here, _ = go.place(view, active)
    title = _short(terminal['title'])
    if here and here['id'] == workspace['id']:
        return {'focused': False, 'label': ('옆 칸의 %s' % title) if title else '옆 칸', 'beside': True}
    if len(workspace['terminals']) > 1 and title and title != workspace['title']:
        return {'focused': False, 'label': '%s의 %s' % (workspace['title'], title)}
    return {'focused': False, 'label': workspace['title'] or title or folder}


def _exec_run(host, payload, env):
    """A run nobody listens to: claude -p (sdk-cli), or codex exec (its transcript says so)."""
    if host == 'claude':
        return env.get('CLAUDE_CODE_ENTRYPOINT') == 'sdk-cli'
    if host == 'codex':
        try:
            with open(payload.get('transcript_path') or '', encoding='utf-8') as handle:
                first = json.loads(handle.readline() or '{}')
        except (OSError, TypeError, ValueError):
            return False
        meta = first.get('payload') if isinstance(first.get('payload'), dict) else first
        return meta.get('source') == 'exec' or meta.get('originator') == 'codex_exec'
    return False


def _conversing(host, payload):
    """A Codex turn that ended inside a voice conversation (its CLI's /voice, the ChatGPT or Codex desktop app's): the
    conversation's own voice is saying the answer, and the turn's end is only a pause, not the work done."""
    if host != 'codex':
        return False
    from .codex_voice import conversing
    return conversing(payload.get('transcript_path'))


def utterance(store, payload, host, environ=None, run=None):
    """What a finished turn says, or None: {'session', 'text', 'engine', 'korean', 'voice'}."""
    env = os.environ if environ is None else environ
    session = payload.get('session_id')
    settings = effective(store, session, env, cwd=payload.get('cwd'))
    if settings['mode'] != 'on':
        return None
    tts = _tts(store)
    if not (settings['engine'] or tts) or _exec_run(host, payload, env) or _conversing(host, payload):
        return None
    said = str(payload.get('last_assistant_message') or '').strip()
    if not said:
        return None
    korean = bool(HANGUL.search(said))
    seen = where(env, run, payload.get('cwd'))
    kind, line = headline(said)
    name = '' if seen['focused'] else re.sub(r'\s*세션$', '', str(seen.get('label') or '')).strip()
    if korean:
        who = ('%s 세션이 ' % spoken(name)) if name else ('' if seen['focused'] else '다른 세션이 ')
        if kind == 'waits':
            text = '%s답을 기다려요. %s' % (who, _cut(line, 120 if seen['focused'] else 60))
        else:
            text = ('%s끝났어요.' % who) + ((' ' + _cut(line, 120)) if seen['focused'] and line else '')
    else:
        who = ('%s session ' % spoken(name)) if name else ('' if seen['focused'] else 'Another session ')
        if kind == 'waits':
            text = '%s%s: %s' % (who, 'waits for you' if who else 'Waiting for you', _cut(line, 120 if seen['focused'] else 60))
        else:
            text = ('%sfinished.' % who if who else 'Done.') + ((' ' + _cut(line, 120)) if seen['focused'] and line else '')
    text = text.strip()
    if not text:
        return None
    return {'session': session, 'text': text, 'engine': settings['engine'], 'korean': korean,
            'voice': settings['voice'], 'tts': tts}


def _cut(text, limit):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit].rsplit(' ', 1)[0] + '…'


def headline(said):
    """The one line of an answer worth hearing (the user, 2026-12-03: "전체 일이 프롬프트로 보여지는 터미널에 그 내용을
    다 말할 수는 없는 거고", "세션이 완료되거나 대답을 기다리거나 할때 알려주고"): ('waits', the question it ends with)
    when it asks the user something (attach.asks_user, the rule Orbit's handoff waits by), else ('done', its first
    sentence, the conclusion an answer leads with)."""
    from .attach import asks_user
    if asks_user(said):
        prose = [line.strip() for line in str(said or '').splitlines() if line.strip()
                 and not line.strip().startswith(('|', '\x60\x60\x60'))]
        asked = clean(prose[-1] if prose else said, 20, 400)
        parts = [p for p in re.split(r'(?<=[.!?。])\s+', asked) if p.strip()]
        return 'waits', (parts[-1] if parts else asked)[:200]
    return 'done', clean(said, 1, 200)


def hook_failure(store, payload, host, environ=None, run=None):
    """A session stopped by an error (Claude Code's StopFailure): one line, wherever you are looking. Returns the pid."""
    env = os.environ if environ is None else environ
    settings = effective(store, payload.get('session_id'), env, cwd=payload.get('cwd'))
    if settings['mode'] != 'on' or _exec_run(host, payload, env):
        return None
    tts = _tts(store)
    if not (settings['engine'] or tts):
        return None
    seen = where(env, run, payload.get('cwd'))
    name = '' if seen['focused'] else re.sub(r'\s*세션$', '', str(seen.get('label') or '')).strip()
    text = ('%s 세션이 오류로 멈췄어요.' % spoken(name)) if name else '이 세션이 오류로 멈췄어요.'
    return spawn(store.home, {'session': payload.get('session_id'), 'text': text, 'engine': settings['engine'],
                              'korean': True, 'voice': settings['voice'], 'tts': tts})


def spoken(text):
    from .go import spoken as said
    return said(text)


def _dir(home):
    path = Path(home) / 'voice'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _slug(value):
    return re.sub(r'[^0-9A-Za-z_-]', '_', str(value or 'cli'))[:80]


def spawn(home, request):
    """A detached speaker: it waits its turn on the voice lock, speaks, and leaves. Returns its pid. Where the sound
    was going when the answer came and who had the microphone then travel with it (audio.py)."""
    request = dict(request)
    request.setdefault('route', audio.device('output'))
    listening = audio.recording()
    request.setdefault('listening', sorted(listening) if listening is not None else None)
    package_root = str(Path(__file__).resolve().parent.parent)
    env = dict(os.environ)
    env['PYTHONPATH'] = package_root + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    with open(Path(home) / 'hooks.log', 'a', encoding='utf-8') as output:
        process = subprocess.Popen([sys.executable, '-m', 'harness.voice', json.dumps(dict(request, home=str(home)))],
                                   stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, env=env,
                                   start_new_session=True)
    (_dir(home) / ('%s.%d.pid' % (_slug(request.get('session')), process.pid))).write_text(str(process.pid))
    return process.pid


def stop(home, session=None):
    """Stop the speakers of one session (None: all of them), speaking or waiting their turn. Returns how many."""
    stopped = 0
    for path in _dir(home).glob(('%s.*.pid' % _slug(session)) if session else '*.pid'):
        try:
            pid = int(path.read_text())
            os.killpg(pid, signal.SIGTERM)              # the speaker and the engine it runs share its process group
            stopped += 1
        except (OSError, ValueError):
            pass
        try:
            path.unlink()
        except OSError:
            pass
    return stopped


LISTED = re.compile(r'^(?P<name>.+?)\s+(?P<locale>[a-z]{2,3}_[A-Za-z0-9]+)\s')


def voices(path):
    """[(name as listed, locale)] of macOS say; [] for another engine or when it cannot be listed."""
    if os.path.basename(path) != 'say':
        return []
    try:
        listed = subprocess.run([path, '-v', '?'], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in listed.splitlines():
        match = LISTED.match(line)
        if match:
            found.append((match.group('name').strip(), match.group('locale')))
    return found


def pick(path, korean, wanted=None, listed=None):
    """The voice to read with: the one set (when installed), else for Korean a ko_KR voice (Yuna first), else None
    (the system voice)."""
    if os.path.basename(path) != 'say':
        return KOREAN_VOICE if korean else None
    listed = voices(path) if listed is None else listed
    names = [name for name, _ in listed]
    if wanted:
        for name in names:
            if name == wanted or name.split(' (')[0] == wanted:
                return name
    if korean:
        korean_voices = [name for name, locale in listed if locale.lower().startswith('ko')]
        for name in korean_voices:
            if name.split(' (')[0] == KOREAN_VOICE:
                return name
        return korean_voices[0] if korean_voices else None
    return None


def command(path, voice):
    """argv that reads its text from stdin."""
    if os.path.basename(path) == 'say':
        return [path] + (['-v', voice] if voice else [])
    return [path, '--stdin'] + (['-v', 'ko'] if voice == KOREAN_VOICE else [])


def limit(text):
    """Seconds a reading may take before it is taken for stuck: Korean is read at about seven characters a second."""
    return 20 + len(str(text or '')) * 0.25


def _note(text):
    print('%s voice: %s' % (time.strftime('%Y-%m-%dT%H:%M:%S'), text), flush=True)   # the speaker writes to hooks.log


def _gone(before, now, probe):
    """The earphone the sound was going to is gone: Bluetooth before, something else now (the speakers)."""
    return probe.wireless(before) and bool(now) and not probe.wireless(now)


def _talking(probe, before):
    """Pids that opened the microphone since the answer came (None: it cannot be told)."""
    now = probe.recording()
    if now is None or before is None:
        return set()
    return set(now) - set(before)


def _wait_for_mic(probe, before, mine, wait=WAIT_FOR_MIC):
    """While someone is talking, a queued reading waits. False: stopped meanwhile, or the microphone stayed open."""
    deadline = time.time() + wait
    while _talking(probe, before):
        if not mine.exists() or time.time() >= deadline:
            return False
        time.sleep(POLL)
    return True


def _wait_for_conversation(probe, mine):
    """While a voice conversation goes on, a queued reading waits until it ends, so it is not said over it and is heard
    after it (the user, 2026-12-21: "대화가 끝날 때까지 기다리는 게 좋을 것 같아. … 서로 이렇게 말을 주고받는 형태가 많기
    때문에"). No time limit of its own: a conversation that quit without closing is over once its transcript goes
    quiet (codex_voice.FRESH). False: stopped meanwhile (new input in its session, voice stop). A probe that cannot
    tell (no conversations) does not wait."""
    going_on = getattr(probe, 'conversations', None)
    if going_on is None:
        return True
    while going_on():
        if not mine.exists():
            return False
        time.sleep(CONVERSATION_POLL)
    return True


def play(argv, text, probe=audio, route=None, before=None, seconds=None):
    """Run the engine on the text and watch it: 'done', or why it was stopped ('earphone gone', 'microphone opened',
    'stuck')."""
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        process.stdin.write(text.encode('utf-8'))
        process.stdin.close()
    except OSError:
        pass
    deadline = time.time() + (seconds if seconds is not None else limit(text))
    while True:
        try:
            process.wait(timeout=POLL)
            return 'done'
        except subprocess.TimeoutExpired:
            pass
        why = None
        if time.time() >= deadline:
            why = 'stuck'
        elif _gone(route, probe.device('output'), probe):
            why = 'earphone gone'
        elif _talking(probe, before) - {process.pid}:
            why = 'microphone opened'
        if why:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
            return why


PLAYERS = (('afplay',), ('paplay',), ('aplay', '-q'), ('ffplay', '-nodisp', '-autoexit', '-loglevel', 'quiet'))


def player(environ=None):
    """argv that plays an audio file named after it (macOS afplay; paplay, aplay or ffplay elsewhere;
    ORBIT_VOICE_PLAYER names another), or None."""
    env = os.environ if environ is None else environ
    chosen = env.get('ORBIT_VOICE_PLAYER')
    if chosen:
        return [chosen] if os.access(chosen, os.X_OK) else None
    for argv in PLAYERS:
        path = shutil.which(argv[0])
        if path:
            return [path] + list(argv[1:])
    return None


def lead_in(path, ms=LEAD_MS):
    """The audio after ms of silence, so a quiet Bluetooth earphone wakes before the first word; the file itself when
    it is not plain PCM WAV (an mp3 starts as it is)."""
    import wave
    try:
        with wave.open(str(path), 'rb') as source:
            params = source.getparams()
            frames = source.readframes(params.nframes)
    except (wave.Error, EOFError, OSError):
        return Path(path)
    padded = Path(str(path) + '.lead.wav')
    quiet = (b'\x80' if params.sampwidth == 1 else b'\x00') * (
        int(params.framerate * ms / 1000) * params.sampwidth * params.nchannels)
    with wave.open(str(padded), 'wb') as target:
        target.setparams(params)
        target.writeframes(quiet + frames)
    return padded


def _render(request):
    """The line spoken into a file by the chosen engine, before the turn in the queue; None: say reads it."""
    tts = request.get('tts')
    if not tts:
        return None
    try:
        from .voice_engines import render
        return render(tts, request['text'], request.get('korean'), _dir(request['home']) / 'lines')
    except Exception as error:  # noqa: BLE001 - a failing engine is read by say, not silence
        _note('%s did not speak (%s); read by say instead' % (tts.get('name'), str(error)[:300]))
        return None


def _speak(request, probe=audio):
    import fcntl
    home = request['home']
    mine = _dir(home) / ('%s.%d.pid' % (_slug(request.get('session')), os.getpid()))
    rendered = _render(request)
    files = [rendered] if rendered else []
    try:
        with open(_dir(home) / 'lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)            # one voice at a time: the others wait here, in order
            if not mine.exists():
                return                                  # stopped while it waited
            if not _wait_for_conversation(probe, mine):
                _note('not read: stopped while it waited for a voice conversation (Codex, ChatGPT) to end')
                return
            before = request.get('listening')
            if not _wait_for_mic(probe, before, mine):
                _note('not read: the microphone stayed open (someone talking) or it was stopped')
                return
            route = probe.device('output')
            if _gone(request.get('route'), route, probe):
                _note('not read: the earphone it was for (%s) is gone; the sound would go to %s'
                      % ((request.get('route') or {}).get('name'), (route or {}).get('name')))
                return
            playing = player() if rendered else None
            if playing:
                sound = lead_in(rendered) if probe.wireless(route) else rendered
                files.append(sound)
                outcome = play(playing + [str(sound)], '', probe, route if probe.wireless(route) else None, before,
                               request.get('seconds') or limit(request['text']))
            elif request.get('engine'):
                voice = pick(request['engine'], request.get('korean'), request.get('voice'))
                text = request['text']
                if probe.wireless(route) and os.path.basename(request['engine']) == 'say':
                    text = '[[slnc %d]]' % LEAD_MS + text     # the earphone wakes before the first word
                outcome = play(command(request['engine'], voice), text, probe,
                               route if probe.wireless(route) else None, before, request.get('seconds'))
            else:
                outcome = 'nothing to read it with (no player for the engine, no say)'
            if outcome != 'done':
                _note('stopped: %s' % outcome)
    finally:
        for path in [mine] + files:
            try:
                Path(path).unlink()
            except OSError:
                pass


def hook_stop(store, payload, host, output=None, environ=None, run=None):
    """The Stop hook's part (cli.py, after Orbit's own): when Orbit lets the turn end, its answer is read (or one
    line), in the background. Returns the speaker's pid or None."""
    if (output or {}).get('decision'):
        return None                                     # Orbit sent the turn back: it has not ended
    said = utterance(store, payload, host, environ, run)
    return spawn(store.home, said) if said else None


def hook_prompt(store, payload):
    """New input in a session stops what that session was reading."""
    session = payload.get('session_id')
    return stop(store.home, session) if session and (Path(store.home) / 'voice').is_dir() else 0


def announce(store, text, session=None, environ=None, force=False):
    """Say one line now (a move, go.py) when events are said here (force: whatever the mode, the answer to turning
    the voice on or off); returns the pid or None."""
    env = os.environ if environ is None else environ
    settings = effective(store, session, env)
    if (settings['mode'] != 'on' and not force) or not text:
        return None
    tts = _tts(store)
    if not (settings['engine'] or tts):
        return None
    return spawn(store.home, {'session': session or 'cli', 'text': text, 'engine': settings['engine'],
                              'korean': bool(HANGUL.search(text)), 'voice': settings['voice'], 'tts': tts})


CONTROL = re.compile(r'^\s*(?:음+[,.]?\s*)?(?:(?:올빗|orbit)\s*(?:의\s*)?)?(?:음성|목소리|보이스|voice)\s*(?:모드\s*)?'
                     r'(?:를|을)?\s*(?P<verb>꺼라|꺼|끄기|끄|켜라|켜기|켜|자동으로|자동|off|on|auto)\s*'
                     r'(?:줘|주세요|줄래)?\s*[.!?。]*\s*$', re.I)
VERBS = {'꺼라': 'off', '꺼': 'off', '끄기': 'off', '끄': 'off', '켜라': 'on', '켜기': 'on', '켜': 'on',
         '자동으로': 'auto', '자동': 'auto', 'off': 'off', 'on': 'on', 'auto': 'auto'}
SAID_ON_CHANGE = {'on': '올빗 음성을 켰어요.', 'off': '올빗 음성을 껐어요. 다시 켜려면 올빗 음성 켜 줘, 라고 하세요.',
                  'auto': '올빗 음성은 이제 클로드의 보이스 모드를 따라요.'}


def control(text):
    """'on', 'off' or 'auto' for a prompt that only asks that of Orbit's voice ("올빗 음성 꺼 줘", "음성 켜", "voice
    auto"), else None: a prompt about anything else goes on to the model ("음성 파일 꺼내 줘")."""
    match = CONTROL.match(str(text or ''))
    return VERBS[match.group('verb').lower()] if match else None


def on_prompt(store, payload, speak=None):
    """The prompt hook's part (the user, 2026-12-03: "이 기능도 온오프를 자유롭게 할 수 있어야 해"): "올빗 음성 꺼/켜/자동"
    sets Orbit's voice for every session (as `cosmos-orbit voice off|on|auto --global` does), says so, and the prompt
    goes no further. None for any other prompt. speak: what says the answer (listen.py), else announce()."""
    how = listen_control(payload.get('prompt'))
    if how:
        return on_listen_prompt(store, payload, how, speak)
    conversation = converse_control(payload.get('prompt'))
    if conversation:
        return on_converse_prompt(store, payload, conversation, speak)
    claude = claude_control(payload.get('prompt'))
    if claude:
        return on_claude_prompt(store, payload, claude, speak)
    want = control(payload.get('prompt'))
    if not want:
        return None
    session = payload.get('session_id')
    configure(store, 'global', mode=want)
    (speak or (lambda text: announce(store, text, session, force=True)))(SAID_ON_CHANGE[want])
    state = effective(store, session, cwd=payload.get('cwd'))
    return {'decision': 'block', 'reason': 'Orbit: voice %s for every session; here it is now %s (%s).'
            % (want, state['mode'], state['mode_source'])}


CLAUDE_CONTROL = re.compile(
    r'^\s*(?:음+[,.]?\s*)?(?P<who>(?:클로드|claude)\s*(?:코드|code)?\s*(?:의\s*)?[,.]?\s*)?/?'
    r'(?:보이스|voice|음성)\s*[,.]?\s*(?:(?:모드|방식|mode)\s*)?(?:를|을|은|는)?\s*'
    r'(?P<verb>탭|텝|tap|홀드|hold|꺼라|꺼|끄기|끄|off|켜라|켜기|켜|on)\s*'
    r'(?:(?:모드|방식|mode)\s*)?(?:으로|로)?\s*'
    r'(?:(?:바꿔|바꾸어|바꿔서|변경해|전환해|설정해|해|돌려)\s*)?(?:줘요|줘|주세요|줄래|요)?\s*[.!?。]*\s*$', re.I)
CLAUDE_VERBS = {'탭': 'tap', '텝': 'tap', 'tap': 'tap', '홀드': 'hold', 'hold': 'hold', '꺼라': 'off', '꺼': 'off',
                '끄기': 'off', '끄': 'off', 'off': 'off', '켜라': 'on', '켜기': 'on', '켜': 'on', 'on': 'on'}
CLAUDE_NAMES = {'tap': ('탭', 'tap'), 'hold': ('홀드', 'hold')}


def claude_control(text):
    """'hold', 'tap', 'on' or 'off' for a prompt that only asks that of Claude Code's /voice ("보이스 탭으로 바꿔 줘",
    "보이스 홀드로", "voice tap", "클로드 보이스 꺼"), else None. Turning it on or off needs Claude named ("보이스 꺼" is
    Orbit's own switch, control()); a prompt about anything else goes on to the model ("보이스 탭 컴포넌트 만들어 줘",
    "음성 탭을 추가해 줘")."""
    match = CLAUDE_CONTROL.match(str(text or ''))
    if not match:
        return None
    want = CLAUDE_VERBS[match.group('verb').lower()]
    if want in ('on', 'off') and not match.group('who'):
        return None
    return want


def _write_json_atomic(path, data):
    """Replace path with data in one rename (a reader never sees half a file), its permissions kept; through a
    symlink the file it points to is replaced, so the link stays."""
    import tempfile
    target = Path(os.path.realpath(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o600
    handle, temporary = tempfile.mkstemp(prefix='.' + target.name + '.', suffix='.orbit-tmp', dir=str(target.parent))
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, str(target))
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


def set_claude_voice(want, environ=None, cwd=None):
    """What Claude Code's "/voice tap|hold|off" (and "/voice" to turn it on) writes to the user's settings, written by
    Orbit: hold or tap turns it on with that mode, on keeps the mode (hold when there was none), off keeps the mode;
    voiceEnabled follows. Every other key is kept and the file is replaced atomically; a file that cannot be read as a
    JSON object is left alone (ValueError). Returns what changed and what this folder's Claude Code now reads (a
    project's or a policy's voice setting overrides the user's)."""
    if want not in ('hold', 'tap', 'on', 'off'):
        raise ValueError("Claude Code's voice is hold, tap, on or off")
    env = os.environ if environ is None else environ
    path = claude_settings_file(env)
    data = {}
    if path.exists():
        raw = path.read_text(encoding='utf-8')
        try:
            data = json.loads(raw) if raw.strip() else {}
        except ValueError as error:
            raise ValueError('%s is not valid JSON (%s); left as it is' % (path, error))
        if not isinstance(data, dict):
            raise ValueError('%s does not hold a JSON object; left as it is' % path)
    section = data.get('voice') if isinstance(data.get('voice'), dict) else {}
    before = {'enabled': section.get('enabled', data.get('voiceEnabled')) is True,
              'mode': section.get('mode') if section.get('mode') in CLAUDE_MODES else None}
    enabled = want != 'off'
    mode = want if want in CLAUDE_MODES else (before['mode'] or ('hold' if enabled else None))
    after = dict(section, enabled=enabled)
    if mode:
        after['mode'] = mode
    changed = after != data.get('voice') or data.get('voiceEnabled') is not enabled
    if changed:
        data['voiceEnabled'] = enabled
        data['voice'] = after
        _write_json_atomic(path, data)
    heard, heard_from = claude_voice(env, cwd)
    reads, reads_from = claude_voice_mode(env, cwd)
    user_file = str(path)
    overridden = [where for where, own in ((heard_from, heard is enabled), (reads_from, not enabled or reads == mode))
                  if where and where != user_file and not own]
    return {'claude_voice': want, 'changed': changed, 'file': user_file, 'enabled': enabled, 'mode': mode,
            'before': before, 'here': {'enabled': heard is True, 'mode': reads},
            'overridden_by': overridden[0] if overridden else None}


def said_for_claude(result, english=False):
    """The one line said after a change of Claude Code's /voice."""
    mode = result['mode']
    if english:
        line = {'off': "Claude Code's voice is off."}.get(result['claude_voice']) or (
            "Claude Code's voice is %s: %s." % (mode, 'tap space to start, tap again to stop and send' if mode == 'tap'
                                                  else 'hold space while you speak'))
        if not result['changed']:
            line = "Claude Code's voice was already %s." % ('off' if not result['enabled'] else mode)
        if result['overridden_by']:
            line += " This project's settings keep it %s here." % (
                'off' if not result['here']['enabled'] else result['here']['mode'])
        return line
    name = CLAUDE_NAMES.get(mode, (mode,))[0] if mode else ''
    if not result['changed']:
        line = '클로드 보이스는 이미 %s.' % ('꺼져 있어요' if not result['enabled'] else name + '예요')
    elif result['claude_voice'] == 'off':
        line = '클로드 보이스를 껐어요.'
    elif mode == 'tap':
        line = '클로드 보이스를 탭으로 바꿨어요. 스페이스를 한 번 누르면 듣고, 다시 누르면 멈추고 보내요.'
    else:
        line = '클로드 보이스를 %s로 %s. 스페이스를 누르고 있는 동안 들어요.' % (
            name, '켰어요' if result['claude_voice'] == 'on' else '바꿨어요')
    if result['overridden_by']:
        here = result['here']
        line += ' 다만 이 프로젝트 설정이 %s 두어서, 여기서는 그대로예요.' % (
            '꺼' if not here['enabled'] else CLAUDE_NAMES.get(here['mode'], (here['mode'],))[0] + '로 정해')
    return line


def on_claude_prompt(store, payload, want, speak=None):
    """"보이스 탭으로" and the like (claude_control): Claude Code's /voice set as asked, the change said (unless Orbit's
    own voice was turned off: then nothing is said), and the prompt goes no further."""
    session = payload.get('session_id')
    cwd = payload.get('cwd')
    try:
        result = set_claude_voice(want, cwd=cwd)
    except (OSError, ValueError) as error:
        return {'decision': 'block', 'reason': "Orbit: Claude Code's /voice was not changed: %s" % error}
    english = not HANGUL.search(str(payload.get('prompt') or ''))
    line = said_for_claude(result, english)
    if effective(store, session, cwd=cwd)['setting'] != 'off':
        (speak or (lambda text: announce(store, text, session, force=True)))(line)
    here = result['here']
    reason = ("Orbit: Claude Code's /voice is now %s in %s (voice.mode, voiceEnabled; every other key kept); every "
              "running Claude Code takes it at the next key press." % (
                  result['mode'] if result['enabled'] else 'off', result['file']))
    if not result['changed']:
        reason = "Orbit: Claude Code's /voice was already %s (%s); nothing written." % (
            result['mode'] if result['enabled'] else 'off', result['file'])
    if result['overridden_by']:
        reason += ' Here %s overrides it: %s.' % (result['overridden_by'],
                                                  here['mode'] if here['enabled'] else 'off')
    return {'decision': 'block', 'reason': reason + ' ' + line}


LISTEN_CONTROL = re.compile(
    r'^\s*(?:음+[,.]?\s*)?(?:(?:올빗|orbit)\s*(?:의\s*)?)?(?:듣기|받아쓰기|listen(?:ing)?)\s*[,.]?\s*'
    r'(?:(?:모드|방식|mode)\s*)?(?:를|을|은|는)?\s*(?P<how>홀드|hold|리슨|listen|탭|tap|지속\s*대화|대화|지속|연속|continuous|고정|pinned|워키토키|walkie|자동|auto)\s*'
    r'(?:(?:모드|방식|mode)\s*)?(?:으로|로)?\s*'
    r'(?:(?:바꿔|바꾸어|바꿔서|변경해|전환해|설정해|해|돌려)\s*)?(?:줘요|줘|주세요|줄래|요)?\s*[.!?。]*\s*$', re.I)
LISTEN_HOWS = {'워키토키': 'walkie', 'walkie': 'walkie', '홀드': 'hold', 'hold': 'hold', '리슨': 'listen', 'listen': 'listen', '탭': 'listen', 'tap': 'listen',
               '대화': 'continuous', '지속': 'continuous', '연속': 'continuous', 'continuous': 'continuous',
               '고정': 'pinned', 'pinned': 'pinned', '자동': 'auto', 'auto': 'auto'}
SAID_ON_LISTEN = {'auto': '올빗 듣기를 자동으로 바꿨어요. 짧게 누르면 한 번 듣고, 누르고 있으면 누르는 동안 듣고, '
                          '두 번 누르면 대화 모드예요.',
                  'walkie': '워키토키 모드예요. 단축키를 누른 동안 듣고 떼면 보내요.',
                  'hold': '올빗 듣기를 홀드로 바꿨어요. 단축키를 누르고 있는 동안만 들어요.',
                  'listen': '올빗 듣기를 리슨으로 바꿨어요. 한 번 누르면 말이 끝날 때까지 듣고 알아서 멈춰요.',
                  'pinned': '단축키를 누르면 선택한 세션에 대화를 고정해요.',
                  'continuous': '올빗 듣기를 대화 모드로 바꿨어요. 한 번 누르면 끌 때까지 계속 들어요.'}
CONVERSE = re.compile(
    r'^\s*(?:음+[,.]?\s*)?(?:(?:올빗|orbit)\s*(?:의\s*)?)?(?:(?P<what>(?:지속\s*)?대화\s*모드|듣기|conversation(?:\s*mode)?|'
    r'listening)\s*(?:를|을|은|는)?\s*(?P<verb>켜라|켜|켜기|시작해|시작|꺼라|꺼|끄기|끄|끝내|끝|종료|그만|멈춰|on|off|start|stop)'
    r'|(?P<enough>그만\s*들어|듣기\s*그만|그만\s*듣기|stop\s*listening))\s*(?:도\s*돼)?\s*(?:해\s*)?'
    r'(?:줘요|줘|주세요|요)?\s*[.!?。]*\s*$', re.I)
STARTS = ('켜라', '켜', '켜기', '시작해', '시작', 'on', 'start')


def converse_control(text):
    """'start' or 'stop' for a prompt (or words heard) that only starts or ends Orbit's continuous listening ("올빗
    대화 모드 켜", "대화 모드 꺼", "그만 들어"), else None ("대화 모드 컴포넌트 만들어 줘", "듣기 평가 문제 만들어 줘")."""
    match = CONVERSE.match(str(text or ''))
    if not match:
        return None
    if match.group('enough'):
        return 'stop'
    return 'start' if match.group('verb').lower() in STARTS else 'stop'


def on_converse_prompt(store, payload, want, speak=None, starter=None):
    """"올빗 대화 모드 켜": continuous listening started away from the session; "대화 모드 꺼", "그만 들어": every
    listening asked to end. The prompt goes no further."""
    from . import listen
    session = payload.get('session_id')
    say = speak or (lambda text: announce(store, text, session, force=True))
    if want == 'start':
        pid = (starter or listen.start_detached)(store.home, 'continuous')
        line = '대화 모드를 켤게요.' if pid else '대화 모드는 이미 켜져 있어요.'
        reason = ('Orbit: continuous listening started (pid %s); say "그만 들어" or press the shortcut to end it.' % pid
                  if pid else 'Orbit: continuous listening is already on.')
        if not pid:
            say(line)                                    # a started one says so itself when its microphone opens
    else:
        asked = listen.stop_all(store.home)
        line = '대화 모드를 끌게요.' if asked else '지금 듣고 있지 않아요.'
        reason = 'Orbit: %d listening(s) asked to end.' % asked
        if not asked:
            say(line)
    return {'decision': 'block', 'reason': reason + ' ' + line}


def speaking(home):
    """Whether one of Orbit's speakers is alive now (its pid file, spawn()): continuous listening drops what it hears
    meanwhile."""
    for path in (Path(home) / 'voice').glob('*.pid'):
        try:
            os.kill(int(path.read_text()), 0)
            return True
        except (OSError, ValueError):
            continue
    return False


def listen_control(text):
    """'auto', 'hold', 'listen' or 'continuous' for a prompt that only asks how Orbit's own listening works ("올빗 듣기 홀드로", "듣기 방식
    리슨으로 바꿔 줘", "listen hold"), else None: "듣기 평가 문제 만들어 줘" goes on to the model. Claude Code's own
    /voice hold/tap is claude_control ("보이스 홀드로")."""
    words = re.sub(r'^(?:올빗|오르빗|orbit)[,，]?\s*', '', str(text or '').strip(), flags=re.I)
    words = words.rstrip('.!?。 ').strip()
    for how, phrase in (
        ('walkie', r'(?:워키\s*토키|무전기)\s*모드(?:로(?:\s*바꿔)?|\s*켜)?'),
        ('continuous', r'(?:선택한|선택된)\s*세션(?:을)?\s*따라가|(?:세션\s*)?고정\s*해제(?:해)?|연속\s*(?:대화(?:\s*모드)?|모드)(?:로(?:\s*바꿔)?|를?\s*켜)?'),
        ('pinned', r'(?:(?:이|지금|현재|선택한)\s*)?세션(?:에|으로|을)?\s*고정(?:해)?|고정\s*대화(?:\s*모드)?(?:로|를?\s*켜)'),
    ):
        if re.fullmatch('(?:' + phrase + r')(?:\s*줘요?|요)?', words):
            return how
    match = LISTEN_CONTROL.match(words)
    return LISTEN_HOWS[match.group('how').lower()] if match else None


def set_listen(store, how):
    """How the shortcut listens, for every session from its next press (listen.py reads it at each press)."""
    from .continuity import settings_path, update_settings
    if how not in ('auto', 'hold', 'listen', 'continuous', 'pinned', 'walkie'):
        raise ValueError('How to listen is auto, hold, listen, continuous, pinned or walkie')
    before = []

    def apply(section):
        before.append(section.get('listen'))
        section['listen'] = how
    update_settings(store, apply, SECTION)
    return {'listen': how, 'was': before[0] if before else None, 'settings_file': str(settings_path(store))}


def on_listen_prompt(store, payload, how, speak=None):
    """"올빗 듣기 홀드로" and the like (listen_control): set for every session, said, and the prompt goes no further."""
    session = payload.get('session_id')
    result = set_listen(store, how)
    if effective(store, session, cwd=payload.get('cwd'))['setting'] != 'off':
        (speak or (lambda text: announce(store, text, session, force=True)))(SAID_ON_LISTEN[how])
    return {'decision': 'block', 'reason': "Orbit: its own listening is now %s for every session (%s), from the "
            "shortcut's next press. %s" % (how, result['settings_file'], SAID_ON_LISTEN[how])}


def configure(store, scope, session=None, mode=None, voice=None, sentences=None, reset=False):
    """\`cosmos-orbit voice on|off|reset\` at one scope; --voice and --sentences are global."""
    changed = {'scope': scope}
    if mode is not None:
        if mode_value(mode) is None:
            raise ValueError('The voice mode is on, off or auto')
        changed['mode'] = mode_value(mode)
    if sentences is not None:
        if sentences_value(sentences) is None:
            raise ValueError('--sentences takes a number from 1 to 20')
        changed['sentences'] = sentences_value(sentences)
    reader = None
    if voice is not None:
        changed['voice'] = str(voice).strip()
        from .voice_engines import speaker, voice_named
        reader = speaker(store)                        # an engine reads now: the voice is that engine's, from its list
        if reader:
            changed['voice'] = voice_named(reader[0], reader[1], changed['voice'])
            changed['voice_of'] = reader[0]
    if scope == 'session' and ('mode' in changed or reset):
        if not session:
            raise ValueError('No session here; add --global, or --session ID')
        store.preference(SESSION_KEY + session, '' if reset else changed['mode'])
        changed['session'] = session
    globals_ = {k: v for k, v in changed.items() if k in ('voice', 'sentences')}
    if scope == 'global' and 'mode' in changed:
        globals_['mode'] = changed['mode']
    if globals_ or (scope == 'global' and reset):
        from .continuity import settings_path, update_settings

        def apply(section):
            if reset and scope == 'global':
                for key in ('mode', 'voice', 'sentences'):
                    section.pop(key, None)
            for key, value in globals_.items():
                if key == 'voice' and reader:
                    engines = section.get('engines') if isinstance(section.get('engines'), dict) else {}
                    entry = engines.get(reader[0]) if isinstance(engines.get(reader[0]), dict) else {}
                    if value:
                        entry['voice'] = value
                    else:
                        entry.pop('voice', None)        # back to the engine's own default
                    if entry:
                        engines[reader[0]] = entry
                    else:
                        engines.pop(reader[0], None)
                    if engines:
                        section['engines'] = engines
                    else:
                        section.pop('engines', None)
                elif key == 'voice' and not value:
                    section.pop('voice', None)
                else:
                    section[key] = value
        update_settings(store, apply, SECTION)
        changed['settings_file'] = str(settings_path(store))
    if reset:
        changed['reset'] = True
    if changed.get('mode') == 'off':                   # off is quiet now, not after the line being read
        changed['stopped'] = stop(store.home, session if scope == 'session' else None)
    return changed


def view(store, session=None, how=None, changed=None):
    result = dict(effective(store, session, cwd=os.getcwd()), session=session, session_from=how)
    heard_on = audio.device('output')
    if heard_on:
        result['heard_on'] = heard_on                  # where answers are heard now: the earphone, the speakers…
        result['microphone'] = audio.device('input')
    if result['engine']:
        result['korean_voice'] = pick(result['engine'], True, result['voice'])
    tts = _tts(store)
    if tts:                                            # an engine reads: its voice is the one heard; say only if it fails
        if result.get('korean_voice'):
            result['say_if_it_fails'] = result['korean_voice']
        result['voice'] = tts.get('voice') or None
        result['korean_voice'] = '%s (%s)' % (tts.get('voice') or 'its default voice', tts['name'])
        if tts.get('voices'):
            result['voices'] = tts['voices']
    elif not result['engine']:
        result['note'] = 'No speech engine found (macOS say, espeak-ng or espeak): nothing is read aloud.'
    if changed:
        result['changed'] = changed
    return result


TRY_LINE = '%d번 목소리예요. 루미 위젯 세션이 답을 기다려요. 92번 PR을 머지할까요?'


def voice_list(store):
    """`cosmos-orbit voice voices`: the voices of the engine that reads now, numbered, the one in use marked."""
    tts = _tts(store)
    if tts:
        listed = tts.get('voices') or ([tts['voice']] if tts.get('voice') else [])
        engine_name, current = tts['name'], tts.get('voice')
    else:
        path = engine()
        listed = [name.split(' (')[0] for name, locale in voices(path or '') if locale.lower().startswith('ko')]
        engine_name = 'say'
        chosen = pick(path, True, effective(store)['voice']) if path else None
        current = (chosen or '').split(' (')[0] or None
    rows = [{'number': n, 'voice': name, 'current': name == current} for n, name in enumerate(listed, 1)]
    if tts and tts['name'] == 'supertonic':
        for row in rows:
            row['kind'] = 'female' if row['voice'].startswith('F') else 'male' if row['voice'].startswith('M') else None
    return {'engine': engine_name, 'voice': current, 'voices': rows,
            'try': 'cosmos-orbit voice try 3 (or "2 7"; none: all of them in turn)',
            'choose': 'cosmos-orbit voice --voice 3 --global'}


def voice_text(listing):
    """`voice voices` for a person: one voice a line, the one in use starred."""
    kinds = {'female': '여성', 'male': '남성'}
    lines = ['%s 목소리 (지금: %s)' % (listing['engine'], listing['voice'] or '기본')]
    for row in listing['voices']:
        lines.append(' %s %2d  %-4s %s' % ('*' if row['current'] else ' ', row['number'], row['voice'],
                                          kinds.get(row.get('kind'), '')))
    lines.append('들어 보기: cosmos-orbit voice try 3   (여러 개: "2 7", 전부: 숫자 없이)')
    lines.append('고르기:    cosmos-orbit voice --voice 3 --global')
    return '\n'.join(line.rstrip() for line in lines)


def try_voices(store, picks=None, text=None, wait=60.0):
    """`cosmos-orbit voice try [N|NAME …]`: one line in each voice asked for (none: every voice), one after another."""
    listing = voice_list(store)
    rows = listing['voices']
    wanted = [p for p in re.split(r'[\s,]+', str(picks or '').strip()) if p]
    chosen = []
    for one in wanted or [str(row['number']) for row in rows]:
        row = next((r for r in rows if str(r['number']) == one or r['voice'].lower() == one.lower()), None)
        if not row:
            raise ValueError('%s has no voice %s; its voices: %s' % (listing['engine'], one, ', '.join(
                '%d %s' % (r['number'], r['voice']) for r in rows)))
        chosen.append(row)
    played = []
    for row in chosen:
        line = text or TRY_LINE % row['number']
        pid = say_now(store, line, row['voice'])['pid']
        deadline = time.time() + wait
        while time.time() < deadline:                  # one at a time, in the order asked
            try:
                if os.waitpid(pid, os.WNOHANG)[0]:     # our own speaker: reaped once it is done
                    break
            except ChildProcessError:
                try:
                    os.kill(pid, 0)
                except OSError:
                    break
            time.sleep(0.1)
        played.append({'number': row['number'], 'voice': row['voice'], 'said': line})
    return {'engine': listing['engine'], 'played': played, 'choose': listing['choose']}


def say_now(store, text, voice=None):
    """cosmos-orbit voice say TEXT: read it now, queued like an answer (a check of the voice and the engine)."""
    path = engine()
    tts = _tts(store)
    if not path and not tts:
        raise ValueError('No speech engine found (macOS say, espeak-ng or espeak; or cosmos-orbit voice install NAME)')
    korean = bool(HANGUL.search(text))
    if tts and voice:                                  # this line only, in another of the engine's voices
        from .voice_engines import catalog, voice_named
        named = voice_named(tts['name'], catalog(store).get(tts['name']) or {}, voice)
        tts = dict(tts, voice=named, voice_other=named)
    wanted = (None if tts else voice) or effective(store)['voice']
    heard = (tts.get('voice') if korean else tts.get('voice_other')) if tts else None
    return {'pid': spawn(store.home, {'session': 'cli', 'text': text, 'engine': path, 'korean': korean,
                                      'voice': wanted, 'tts': tts}),
            'tts': (tts or {}).get('name') or 'say',
            'voice': (heard or None) if tts else (pick(path, korean, wanted) if path else None), 'engine': path}


if __name__ == '__main__':
    _speak(json.loads(sys.argv[1]))
