"""Orbit's own voice engines: what speaks (TTS) and what listens (STT), installed only when asked.

The user, 2026-12-03: "오픈 소스중에 성능 좋고 쓸만한 STT TTS 그리고 인기있는 것으로 올빗에 연동해서 사용을 하면 어떨까해. 그리고
다른 모델이나 서비스로 변경이 가능하도록 확장성 있게 구성을 하고 기본이 아닌 옵션 설치형으로 하면 올빗에 명령으로 설치가 되는 형태이면
좋을거야.", then "아예 자체 STT TTS를 갖추고 우리만의 하네스의 기능으로 따로 구축을 하도록 해."

An engine is data: ENGINES below, or your own under settings.json "voice" -> "engines" -> NAME with the same keys (a
listed one there changes only what you give, its voice say). Its kind (tts or stt); what it installs (Python packages,
in an environment of its own under <home>/voice/engines/NAME, never Orbit's or the system's); the steps that fetch its
model (prepare); and the argv that does the work:
  speak:      {text} {wav} {lang} {voice}   writes the audio file {wav}; its voice and the voices it has (voices)
  transcribe: {audio} {out} {lang}          writes {out}/<the audio's stem>.txt
with {dir} the engine's folder, {bin} its environment's bin and {model} its model. Nothing of it comes with Orbit: say
speaks until `cosmos-orbit voice install NAME`, which installs, fetches the model, checks with one Korean line and
selects it; `voice use NAME` picks another, `voice remove NAME` deletes one. An engine that sends what it reads out
of this machine (sends_out) is installed and selected only with --allow-remote. A selected engine that is missing or
fails is not silence: the line is read by say (voice.py). `voice --voice NAME` picks the voice of the engine that
reads now (supertonic: F1-F5, M1-M5; say: a macOS voice), `voice say --voice NAME "…"` tries one for a line.

Measured on an M4 Pro, 2026-12-03, reading "루미 위젯 세션이 답을 기다려요. 92번 PR을 머지하고 설치할까요?", each engine's audio
written back by Whisper large-v3-turbo:
  say (Yuna)                2.3 s                                          "위잭" for 위젯
  supertonic 3              2.4 s as a process (1.0 s of it generating)    word for word
  chatterbox multilingual   11.4 s warm on MPS                             "92번 PR을" garbled      (not listed)
  MeloTTS                   its Korean path did not run on a clean install                         (not listed)
  Kokoro v1.0               no Korean                                                              (not listed)
  whisper large-v3-turbo (mlx-whisper): 5 s of speech written in 3.1 s as a process, most of it loading the model.
Supertonic's repository was archived in 2026-09 (Supertone dissolved); the MIT code and the open weights keep
working, and another engine is one entry away.

Fetched once, then on this Mac only (the user, 2026-12-07: "외부 모델도 다운받아서 실행을 해야 하는 거잖아? 따라서
온오프 및 미사용해도 문제가 없어야 하는거지."). Only `voice install` goes online. An installed engine runs with
RUN_OFFLINE: measured 2026-12-07, mlx-whisper asked huggingface.co for its 4 files on every transcription, and with
its model folder emptied it started fetching the 1.6 GB again in the middle of a listening (supertonic likewise, 26
files); offline it reads from its folder (2.6 s, the same words) and a missing model fails in about 2 s, raised as
ModelMissing so the listener says to install it again and the reader falls back to say. Every file an engine writes
stays in its folder (HF_HOME for supertonic too, whose Hugging Face logs went to ~/.cache), so `voice remove` leaves
nothing behind; removing the listening engine in use also turns this home's shortcut off (hotkey.py), giving the keys
back to other apps.
"""
import contextlib
import json
from select import select as wait_readable
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time

KINDS = ('tts', 'stt')
RUN_OFFLINE = {'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'}   # what an installed engine runs with: no fetching
MISSING = re.compile(r'outgoing traffic has been disabled|cached snapshot folder|LocalEntryNotFound|'
                     r'offline mode is enabled', re.I)                # Hugging Face's words for "not on this disk"
PYTHONS = ('python3.13', 'python3.12', 'python3.11', 'python3.10')
CHECK_LINE = '올빗 음성 엔진을 설치했어요.'
CHECK_HEARD = '올빗 듣기 시험입니다.'
PLACE = re.compile(r'\{(\w+)\}')
ENGINES = {
    'say': {'kind': 'tts', 'title': 'macOS say (built in; espeak-ng or espeak elsewhere)', 'builtin': True},
    'supertonic': {
        'kind': 'tts', 'title': 'Supertonic 3: on-device neural voice, Korean among its 31 languages',
        'license': 'MIT code, OpenRAIL-M weights', 'size': 'about 0.5 GB', 'python': '>=3.10',
        'packages': ['supertonic==1.3.1'], 'env': {'SUPERTONIC_CACHE_DIR': '{dir}/models', 'HF_HOME': '{dir}/hf'},
        'prepare': [['{bin}/supertonic', 'download']],
        'speak': ['{bin}/supertonic', 'tts', '{text}', '-o', '{wav}', '--lang', '{lang}', '--voice', '{voice}'],
        'voice': 'F1', 'voices': ['F1', 'F2', 'F3', 'F4', 'F5', 'M1', 'M2', 'M3', 'M4', 'M5'], 'ext': 'wav',
        'note': 'its repository was archived in 2026-09 (Supertone dissolved); the code and the weights keep working'},
    'whisper': {
        'kind': 'stt', 'title': 'Whisper large-v3-turbo on Apple Silicon (mlx-whisper)', 'license': 'MIT',
        'size': 'about 2.5 GB', 'python': '>=3.10', 'requires': 'darwin-arm64',
        'packages': ['mlx-whisper==0.4.3'], 'env': {'HF_HOME': '{dir}/models', 'HF_HUB_DISABLE_TELEMETRY': '1'},
        'model': 'mlx-community/whisper-large-v3-turbo',
        'prepare': [['{bin}/python', '-c', 'from huggingface_hub import snapshot_download as get; get("{model}")']],
        'transcribe': ['{bin}/mlx_whisper', '{audio}', '--model', '{model}', '--language', '{lang}', '--output-dir',
                       '{out}', '--output-format', 'json', '--word-timestamps', 'True', '--verbose', 'False']},
    'edge': {
        'kind': 'tts', 'title': "Microsoft Edge's neural voices (edge-tts): each line is sent to Microsoft",
        'license': 'edge-tts is LGPL-3.0; the voices are a Microsoft service', 'size': 'a few MB', 'python': '>=3.9',
        'sends_out': 'Microsoft (speech.platform.bing.com)', 'packages': ['edge-tts'], 'ext': 'mp3',
        'voice': 'ko-KR-SunHiNeural', 'voice_other': 'en-US-AvaNeural',
        'speak': ['{bin}/edge-tts', '--text', '{text}', '--voice', '{voice}', '--write-media', '{wav}']},
}


def engines_dir(home):
    return Path(home) / 'voice' / 'engines'


def folder(home, name):
    return engines_dir(home) / name


def _section(store):
    from .continuity import read_settings
    data = read_settings(store)[0] or {}
    section = data.get('voice')
    return section if isinstance(section, dict) else {}


def catalog(store=None, section=None):
    """Every engine by name: the listed ones, yours (settings "voice" -> "engines") added or changing a listed one."""
    if section is None:
        section = _section(store) if store is not None else {}
    found = {name: dict(spec) for name, spec in ENGINES.items()}
    mine = section.get('engines')
    for name, spec in (mine.items() if isinstance(mine, dict) else ()):
        if isinstance(spec, dict) and re.fullmatch(r'[A-Za-z0-9_.-]+', str(name)):
            found[name] = dict(found.get(name, {}), **spec)
    return found


def fill(argv, values):
    """The argv with each {name} it has a value for filled in; the others are left as they are."""
    def one(part):
        return PLACE.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), str(part))
    return [one(part) for part in argv]


def _base(home, name, spec):
    where = folder(home, name)
    return {'dir': str(where), 'bin': str(where / 'venv' / 'bin'), 'model': spec.get('model') or ''}


def _env(home, name, spec):
    base = _base(home, name, spec)
    return {key: fill([value], base)[0] for key, value in (spec.get('env') or {}).items()}


def _run_env(home, name, spec):
    """What the engine runs with once installed: its own env, offline (only `voice install` fetches)."""
    return dict(_env(home, name, spec), **RUN_OFFLINE)


class ModelMissing(RuntimeError):
    """The engine ran offline and its model is not on this Mac: `cosmos-orbit voice install NAME` fetches it again."""


def _failed(run, done):
    said = (done.stderr or done.stdout or '').strip()[-300:]
    name = run.get('name')
    if MISSING.search(done.stderr or '') or MISSING.search(done.stdout or ''):
        missing = ModelMissing('%s has no model on this Mac (it runs offline; cosmos-orbit voice install %s fetches it '
                               'again): %s' % (name, name, said))
        missing.engine = name
        return missing
    return RuntimeError('%s failed (exit %s): %s' % (name, done.returncode, said))


def machine():
    return '%s-%s' % (sys.platform, platform.machine())


def supported(spec):
    return not spec.get('requires') or spec['requires'] == machine()


def _program(spec):
    argv = spec.get('speak') or spec.get('transcribe') or []
    first = str(argv[0]) if argv else ''
    return first if first and '{' not in first else None


def installed(home, name, spec):
    """Ready to run: built in, installed by `voice install`, or your own whose program is on this machine."""
    if spec.get('builtin'):
        return True
    if (folder(home, name) / 'installed.json').exists():
        return True
    if not spec.get('packages') and not spec.get('prepare'):
        program = _program(spec)
        return bool(program and (shutil.which(program) or os.access(program, os.X_OK)))
    return False


def selected(section, kind):
    """The engine chosen for a kind: tts says 'say' when none is, stt None."""
    value = str(section.get(kind) or '').strip()
    return value or ('say' if kind == 'tts' else None)


def runner(store, kind, section=None):
    """What a speaker or a listener needs to run the chosen engine away from the store (argv and env filled but for
    the call), or None: say chosen, or the chosen one missing, unsupported here, or sending out without consent."""
    section = _section(store) if section is None else section
    name = selected(section, kind)
    specs = catalog(section=section)
    spec = specs.get(name or '')
    if not spec or spec.get('builtin') or spec.get('kind') != kind or not supported(spec):
        return None
    if not installed(store.home, name, spec):
        return None
    if spec.get('sends_out') and name not in (section.get('remote_ok') or []):
        return None
    base = _base(store.home, name, spec)
    return {'name': name, 'kind': kind, 'argv': fill(spec.get('speak' if kind == 'tts' else 'transcribe') or [], base),
            'env': _run_env(store.home, name, spec), 'ext': spec.get('ext') or 'wav', 'voice': spec.get('voice') or '',
            'voice_other': spec.get('voice_other') or spec.get('voice') or '', 'voices': list(spec.get('voices') or [])}


def speaker(store, section=None):
    """The engine that reads now when it is not say: (name, spec), or None (say chosen, or an unknown name)."""
    section = _section(store) if section is None else section
    name = selected(section, 'tts')
    spec = catalog(section=section).get(name or '')
    if not spec or spec.get('builtin') or spec.get('kind') != 'tts':
        return None
    return name, spec


def voice_named(name, spec, wanted):
    """The engine's own name for a voice asked for (any case), checked against its list when it has one."""
    wanted = str(wanted or '').strip()
    listed = [str(v) for v in spec.get('voices') or []]
    if not wanted or not listed:
        return wanted
    if wanted.isdigit() and 1 <= int(wanted) <= len(listed):
        return listed[int(wanted) - 1]                 # its number in `voice voices`
    for one in listed:
        if one.lower() == wanted.lower():
            return one
    raise ValueError('%s reads with %s; not %s' % (name, ', '.join(listed), wanted))


def render(run, text, korean, where, timeout=60):
    """One line spoken into a file by an engine (runner()): its path. Raises RuntimeError when the engine fails."""
    Path(where).mkdir(parents=True, exist_ok=True)
    out = Path(where) / ('line.%d.%d.%s' % (os.getpid(), int(time.time() * 1000), run.get('ext') or 'wav'))
    voice = run.get('voice') if korean else run.get('voice_other')
    argv = fill(run['argv'], {'text': text, 'wav': str(out), 'lang': 'ko' if korean else 'en', 'voice': voice or ''})
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
                              env=dict(os.environ, **(run.get('env') or {})))
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError('%s did not run: %s' % (run.get('name'), error))
    if done.returncode != 0 or not out.exists() or out.stat().st_size < 100:
        try:
            out.unlink()
        except OSError:
            pass
        raise _failed(run, done)
    return out


WORD_FLOOR = 0.5   # every word below this: words made up from a noise, not said (measured on an M4 Pro, 2026-12-03:
                   # pink noise written as "감사합니다." at 0.18; the same said by Supertonic 1.00; "루미 위젯으로 옮겨줘"
                   # 0.88-0.98; Whisper's no_speech_prob was 0 for all of them in mlx-whisper, so it cannot tell)


def heard_of(data):
    """(text, dropped) from an engine's JSON (segments, their words with a probability): the words, or '' and what
    was written when every word is below WORD_FLOOR."""
    segments = data.get('segments') if isinstance(data, dict) else None
    segments = segments if isinstance(segments, list) else []
    text = ''.join(str(s.get('text') or '') for s in segments if isinstance(s, dict)).strip() \
        or str((data or {}).get('text') or '').strip()
    words = [w for s in segments if isinstance(s, dict) for w in (s.get('words') or []) if isinstance(w, dict)]
    chances = [w['probability'] for w in words if isinstance(w.get('probability'), (int, float))]
    if text and chances and max(chances) < WORD_FLOOR:
        return '', text
    return text, None


@contextlib.contextmanager
def conversation_transcriber(engine, korean, fallback):
    """Keep the bundled MLX engine warm; respect custom engine commands and environments."""
    spec = ENGINES['whisper']
    argv = (engine or {}).get('argv', [])
    if not argv or engine.get('name') != 'whisper':
        yield fallback
        return
    bin_dir = Path(argv[0]).parent
    expected = fill(spec['transcribe'], {'bin': bin_dir, 'model': spec['model']})
    if argv != expected:
        yield fallback
        return
    try:
        worker = subprocess.Popen([str(bin_dir / 'python'), '-u', str(Path(__file__).with_name('whisper_stream.py')),
                                   spec['model'], 'ko' if korean else 'en'], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                  env=dict(os.environ, **engine['env']))
    except OSError:
        yield fallback
        return

    def recognize(path):
        if worker.poll() is None:
            try:
                worker.stdin.write(json.dumps(str(path)) + '\n')
                worker.stdin.flush()
                if wait_readable([worker.stdout], [], [], 120)[0]:
                    result = json.loads(worker.stdout.readline())
                    return heard_of(result)[0]
            except (OSError, ValueError):
                pass
            worker.kill()
            worker.wait()
        return fallback(path)

    try:
        yield recognize
    finally:
        worker.stdin.close()
        try:
            worker.wait(timeout=3)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()
        worker.stdout.close()


def transcribe(run, audio, korean=True, where=None, timeout=120, details=None):
    """What was said in an audio file, by an engine (runner() of kind stt). Raises RuntimeError when it fails. An
    engine writing JSON with word probabilities has its made-up words dropped (heard_of; details['dropped'])."""
    where = Path(where or Path(audio).parent) / ('heard.%d.%d' % (os.getpid(), int(time.time() * 1000)))
    where.mkdir(parents=True, exist_ok=True)              # its own folder: what it writes is the one .txt there
    argv = fill(run['argv'], {'audio': str(audio), 'out': str(where), 'lang': 'ko' if korean else 'en'})
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
                              env=dict(os.environ, **(run.get('env') or {})))
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError('%s did not run: %s' % (run.get('name'), error))
    written = sorted(where.glob('*.txt'))
    as_json = sorted(where.glob('*.json'))
    if done.returncode != 0 or not (written or as_json):
        shutil.rmtree(where, ignore_errors=True)
        raise _failed(run, done)
    if as_json:
        try:
            text, dropped = heard_of(json.loads(as_json[0].read_text(encoding='utf-8')))
        except ValueError as error:
            raise RuntimeError('%s wrote JSON that does not read: %s' % (run.get('name'), error))
        if dropped and details is not None:
            details['dropped'] = dropped
    else:
        text = written[0].read_text(encoding='utf-8').strip()
    shutil.rmtree(where, ignore_errors=True)
    return text


def _python_for(want):
    """An interpreter that satisfies '>=3.N' for the engine's environment, else None."""
    match = re.match(r'>=\s*3\.(\d+)', str(want or '>=3.9'))
    minor = int(match.group(1)) if match else 9
    for candidate in (sys.executable,) + PYTHONS + ('python3',):
        path = shutil.which(candidate) if os.sep not in candidate else candidate
        if not path:
            continue
        try:
            got = subprocess.run([path, '-c', 'import sys; print(sys.version_info[1])'], capture_output=True,
                                 text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if got.isdigit() and int(got) >= minor:
            return path
    return None


def _steps(home, name, spec):
    """The commands an install runs, in order."""
    base = _base(home, name, spec)
    steps = []
    if spec.get('packages'):
        venv = folder(home, name) / 'venv'
        uv = shutil.which('uv')
        if not (venv / 'bin' / 'python').exists():
            if uv:
                steps.append([uv, 'venv', '--quiet', '--python', spec.get('python') or '>=3.9', str(venv)])
            else:
                python = _python_for(spec.get('python'))
                if not python:
                    raise ValueError('%s needs Python %s for its own environment, or uv (https://docs.astral.sh/uv/) '
                                     'to fetch one; neither is on this machine' % (name, spec.get('python')))
                steps.append([python, '-m', 'venv', str(venv)])
        if uv:
            steps.append([uv, 'pip', 'install', '--quiet', '--python', str(venv / 'bin' / 'python')]
                         + list(spec['packages']))
        else:
            steps.append([str(venv / 'bin' / 'python'), '-m', 'pip', 'install', '--quiet'] + list(spec['packages']))
    for argv in spec.get('prepare') or []:
        steps.append(fill(argv, base))
    return steps


def check(home, name, spec, where):
    """One Korean line through the engine: what it took and what came out (a file, or the words heard)."""
    base = _base(home, name, spec)
    started = time.time()
    if spec.get('kind') == 'tts':
        run = {'name': name, 'argv': fill(spec['speak'], base), 'env': _run_env(home, name, spec),
               'ext': spec.get('ext') or 'wav', 'voice': spec.get('voice') or '', 'voice_other': spec.get('voice') or ''}
        out = render(run, CHECK_LINE, True, where)
        size = out.stat().st_size
        out.unlink()
        return {'line': CHECK_LINE, 'seconds': round(time.time() - started, 2), 'bytes': size}
    say = shutil.which('say')
    if not say:
        return {'skipped': 'no macOS say to make a Korean sample with'}
    sample = Path(where) / 'heard.aiff'
    subprocess.run([say, '-v', 'Yuna', '-o', str(sample), CHECK_HEARD], capture_output=True, timeout=60)
    if not sample.exists():
        return {'skipped': 'macOS say made no Korean sample (no Korean voice?)'}
    started = time.time()
    run = {'name': name, 'argv': fill(spec['transcribe'], base), 'env': _run_env(home, name, spec)}
    heard = transcribe(run, sample, True, where)
    return {'said': CHECK_HEARD, 'heard': heard, 'seconds': round(time.time() - started, 2)}


def install(store, name, allow_remote=False, out=None, timeout=3600):
    """`cosmos-orbit voice install NAME`: its own environment, its packages, its model, one Korean line through it,
    then it is selected for its kind. Progress goes to out (the terminal); a failed step names itself."""
    section = _section(store)
    specs = catalog(section=section)
    spec = specs.get(name)
    if not spec:
        raise ValueError('No engine named %r; there are: %s' % (name, ', '.join(sorted(specs))))
    if spec.get('builtin'):
        return dict(select(store, name), note='built in: nothing to install')
    if not supported(spec):
        raise ValueError('%s runs on %s; this machine is %s' % (name, spec['requires'], machine()))
    if spec.get('sends_out') and not allow_remote:
        raise ValueError('%s sends every line it reads to %s. Install it with --allow-remote if you agree.'
                         % (name, spec['sends_out']))
    where = folder(store.home, name)
    where.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, **_env(store.home, name, spec))
    started = time.time()
    for argv in _steps(store.home, name, spec):
        if out is not None:
            print('orbit voice install %s: %s' % (name, ' '.join(argv)[:200]), file=out, flush=True)
        try:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError('install of %s failed at %s: %s' % (name, ' '.join(argv)[:200], error))
        if done.returncode != 0:
            raise ValueError('install of %s failed at %s (exit %d)' % (name, ' '.join(argv)[:200], done.returncode))
    try:
        checked = check(store.home, name, spec, where)
    except RuntimeError as error:
        raise ValueError('%s installed, but its check failed: %s' % (name, error))
    record = {'engine': name, 'kind': spec['kind'], 'packages': spec.get('packages') or [], 'model': spec.get('model'),
              'installed_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'install_seconds': round(time.time() - started, 1),
              'check': checked, 'folder': str(where)}
    (where / 'installed.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    return dict(record, **select(store, name, allow_remote))


def select(store, name, allow_remote=False):
    """`cosmos-orbit voice use NAME`: the engine for its kind (say: back to the built-in voice)."""
    from .continuity import update_settings
    section = _section(store)
    specs = catalog(section=section)
    spec = specs.get(name)
    if not spec:
        raise ValueError('No engine named %r; there are: %s' % (name, ', '.join(sorted(specs))))
    if not supported(spec):
        raise ValueError('%s runs on %s; this machine is %s' % (name, spec['requires'], machine()))
    if not installed(store.home, name, spec):
        raise ValueError('%s is not installed: cosmos-orbit voice install %s' % (name, name))
    if spec.get('sends_out') and not allow_remote:
        raise ValueError('%s sends every line it reads to %s. Choose it with --allow-remote if you agree.'
                         % (name, spec['sends_out']))
    kind = spec['kind']

    def apply(section):
        if spec.get('builtin'):
            section.pop(kind, None)
        else:
            section[kind] = name
        if spec.get('sends_out'):
            section['remote_ok'] = sorted(set(section.get('remote_ok') or []) | {name})
    update_settings(store, apply, 'voice')
    return {'selected': {kind: name}}


def remove(store, name):
    """`cosmos-orbit voice remove NAME`: its folder deleted; when it was chosen, its kind goes back (say, or none)."""
    from .continuity import update_settings
    specs = catalog(store)
    spec = specs.get(name)
    if not spec:
        raise ValueError('No engine named %r; there are: %s' % (name, ', '.join(sorted(specs))))
    if spec.get('builtin'):
        raise ValueError('%s is built in; choose another with cosmos-orbit voice use NAME' % name)
    kind = spec.get('kind')
    chosen = _section(store).get(kind) == name
    released = None
    if chosen and kind == 'stt':                        # nothing left to listen with: this home's shortcut goes off
        from . import hotkey, listen                    # (the keys back to other apps) and no listening runs on it
        released = hotkey.release(store)
        listen.end_all(store.home)
    elif chosen and kind == 'tts':
        from .voice import stop
        stop(store.home)                                # not deleted under a line being read
    where = folder(store.home, name)
    existed = where.exists()
    if existed:
        shutil.rmtree(where)

    def apply(section):
        if section.get(kind) == name:
            section.pop(kind, None)
        if name in (section.get('remote_ok') or []):
            section['remote_ok'] = [n for n in section['remote_ok'] if n != name]
    update_settings(store, apply, 'voice')
    result = {'removed': name, 'deleted': str(where) if existed else None,
              'now': {kind: selected(_section(store), kind)}}
    if released is not None:
        result['hotkey'] = released
    return result


def listing(store):
    """`cosmos-orbit voice engines`: each engine, whether it is here and chosen, and what it would send out."""
    section = _section(store)
    rows = []
    for name, spec in sorted(catalog(section=section).items(), key=lambda item: (item[1].get('kind', ''), item[0])):
        row = {'name': name, 'kind': spec.get('kind'), 'title': spec.get('title') or '',
               'installed': installed(store.home, name, spec), 'selected': selected(section, spec.get('kind')) == name,
               'runs_here': supported(spec)}
        for key in ('size', 'license', 'sends_out', 'note', 'voice', 'voices'):
            if spec.get(key):
                row[key] = spec[key]
        record = folder(store.home, name) / 'installed.json'
        if record.exists():
            try:
                row['check'] = json.loads(record.read_text(encoding='utf-8')).get('check')
            except ValueError:
                pass
        rows.append(row)
    return {'engines': rows, 'selected': {kind: selected(section, kind) for kind in KINDS},
            'install': 'cosmos-orbit voice install NAME', 'folder': str(engines_dir(store.home))}
