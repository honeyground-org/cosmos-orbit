#!/usr/bin/env python3
"""Orbit's own voice engines and its on/off/auto switch (voice_engines.py, voice.py). Model-free: a fake speech
engine, a fake listening engine, a fake player and a fake say; nothing is said aloud and nothing is downloaded
(ORBIT_VOICE_REAL_HOME, a home where supertonic and whisper were installed, adds the real round trip).

① nothing comes with Orbit: say speaks, no listening engine; the listed engines (supertonic, whisper, edge) are not
   installed; one for another machine is refused
② `voice install` of an engine of your own (settings "voice" -> "engines"): its prepare step runs, one Korean line
   goes through it, installed.json is written and it is chosen; `voice use` of one not installed is refused
③ through the real Stop hook: the chosen engine speaks the line (Korean, its voice) and the player plays its file;
   say says nothing
④ never silence: the engine failing, or its folder gone, and say reads the line instead
⑤ an engine that sends what it reads out: refused without --allow-remote; chosen with it; set by hand without the
   consent it is not used (say reads)
⑥ `voice remove`: the folder is deleted and say speaks again; say cannot be removed; an unknown name lists the others
⑦ the switch: auto (built in) follows /voice, on speaks with /voice off, off is silent with /voice on, auto again
⑧ said through the real prompt hook: "올빗 음성 꺼 줘" / "올빗 음성 켜" / "음성 자동으로" set it for every session and
   are answered by Orbit (the off is still said); controls: "음성 파일 꺼내 줘" and a long prompt go on to the model
⑨ a Bluetooth lead-in: silence before a WAV line; an mp3 is played as it is
⑩ listening: a listening engine writes what was said; one that fails says so
⑪ the voice is the reading engine's: --voice sets that engine's voice from its own list (any case; another is refused,
   naming the list), status shows it, the real Stop hook reads with it, voice say --voice tries one for a line, ""
   goes back to its own; voice voices lists them by number, voice try N… reads one line in each in order, --voice
   takes the number; control: with say reading, --voice sets say's voice
⑫ fetched once, then on this Mac only: install's prepare step runs online, its check and every use offline
   (HF_HUB_OFFLINE); a reading engine without its model: say reads, hooks.log names the install; a listening one:
   ModelMissing; supertonic and whisper keep their Hugging Face files in their own folders; control: another failure
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
for name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_VOICE', 'ORBIT_VOICE_ENGINE', 'ORBIT_VOICE_PLAYER', 'CLAUDE_CODE_SESSION_ID',
             'CODEX_THREAD_ID', 'TMUX', 'TMUX_PANE', 'CMUX_SURFACE_ID', 'CMUX_PANEL_ID', 'CMUX_WORKSPACE_ID',
             'CMUX_BUNDLED_CLI_PATH', 'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CONFIG_DIR', 'CLAUDE_PROJECT_DIR'):
    os.environ.pop(name, None)
os.environ['CODEX_HOME'] = tempfile.mkdtemp(prefix='orbit-codex-')   # never the user's own Codex: a voice conversation going on there makes every reading wait (voice.py)

from harness import voice, voice_engines  # noqa: E402
from harness.continuity import read_settings, update_settings  # noqa: E402
from harness.store import Store  # noqa: E402

FAILED = []


def check(label, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + label + ('' if ok else '  ' + str(detail)[:500]))
    if not ok:
        FAILED.append(label)


WORK = Path(tempfile.mkdtemp(prefix='orbit-engines-'))
LOG = WORK / 'heard.log'


def script(path, body):
    path.write_text('#!' + sys.executable + '\n' + body)
    path.chmod(0o755)
    return str(path)


FAKE_TTS = script(WORK / 'fake-tts', '''
import json, os, sys, wave
out, text, lang, voice = sys.argv[1:5]
with open(os.environ['FAKE_LOG'], 'a') as log:
    log.write(json.dumps({'who': 'tts', 'text': text, 'lang': lang, 'voice': voice}, ensure_ascii=False) + '\\n')
if os.environ.get('FAKE_TTS_FAIL'):
    sys.exit(3)
with wave.open(out, 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b'\\x01\\x00' * 1600)
''')
FAKE_STT = script(WORK / 'fake-stt', '''
import os, sys
audio, out = sys.argv[1:3]
if os.environ.get('FAKE_STT_FAIL'):
    sys.exit(4)
open(os.path.join(out, os.path.splitext(os.path.basename(audio))[0] + '.txt'), 'w').write('루미 위젯으로 옮겨 줘\\n')
''')
FAKE_PLAYER = script(WORK / 'fake-player', '''
import json, os, sys, wave
path = sys.argv[1]
frames = None
try:
    with wave.open(path, 'rb') as w:
        frames = w.getnframes()
except Exception:
    pass
with open(os.environ['FAKE_LOG'], 'a') as log:
    log.write(json.dumps({'who': 'player', 'file': path, 'frames': frames}) + '\\n')
''')
FAKE_SAY = script(WORK / 'fake-say', '''
import json, os, sys
text = sys.stdin.read()
with open(os.environ['FAKE_LOG'], 'a') as log:
    log.write(json.dumps({'who': 'say', 'text': text}, ensure_ascii=False) + '\\n')
''')
CLAUDE_HOME = WORK / 'claude'
CLAUDE_HOME.mkdir()


def slash_voice(on):
    (CLAUDE_HOME / 'settings.json').write_text(json.dumps({'voiceEnabled': on, 'voice': {'enabled': on}}))


slash_voice(True)
os.environ.update(CLAUDE_CONFIG_DIR=str(CLAUDE_HOME), FAKE_LOG=str(LOG), ORBIT_VOICE_PLAYER=FAKE_PLAYER,
                  ORBIT_VOICE_ENGINE=FAKE_SAY)
voice.POLICY_FILES = ()
home = WORK / 'home'
store = Store(home)


def own(name, **spec):
    def apply(section):
        section.setdefault('engines', {})[name] = spec
    update_settings(store, apply, 'voice')


def section():
    return (read_settings(store)[0] or {}).get('voice') or {}


def events(count, wait=12.0):
    deadline = time.time() + wait
    while time.time() < deadline:
        got = [json.loads(line) for line in LOG.read_text().splitlines()] if LOG.exists() else []
        if len(got) >= count:
            time.sleep(0.3)
            return [json.loads(line) for line in LOG.read_text().splitlines()]
        time.sleep(0.1)
    return [json.loads(line) for line in LOG.read_text().splitlines()] if LOG.exists() else []


def reset():
    if LOG.exists():
        LOG.unlink()


def hook(event, payload, host='claude', **env):
    return subprocess.run([sys.executable, '-m', 'harness.cli', '--home', str(home), 'hook', event, '--host', host],
                          input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, PYTHONPATH=str(ROOT), CLAUDE_CODE_ENTRYPOINT='cli', **env),
                          cwd=str(WORK))


def cli(*args):
    return subprocess.run([sys.executable, '-m', 'harness.cli', '--home', str(home), 'voice'] + list(args),
                          capture_output=True, text=True, timeout=120, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                          cwd=str(WORK))


STOP = {'session_id': 'e-1', 'cwd': str(WORK), 'stop_hook_active': False,
        'last_assistant_message': '설치를 마쳤습니다. 테스트는 모두 통과했습니다.'}

# ① nothing comes with Orbit
listed = voice_engines.listing(store)
rows = {row['name']: row for row in listed['engines']}
check('① say speaks and nothing listens until an engine is installed', listed['selected'] == {'tts': 'say', 'stt': None},
      listed['selected'])
check('① the listed engines are not installed', all(not rows[n]['installed'] for n in ('supertonic', 'whisper', 'edge'))
      and rows['say']['installed'], rows)
check('① edge says where it sends what it reads', 'Microsoft' in rows['edge'].get('sends_out', ''), rows['edge'])
own('elsewhere', kind='tts', requires='plan9-mips', packages=['x'], speak=['{bin}/x', '{wav}'])
done = cli('install', 'elsewhere')
check('① an engine for another machine is refused', done.returncode != 0 and 'plan9-mips' in done.stdout + done.stderr,
      done.stdout + done.stderr)

# ② an engine of your own, installed by Orbit's command
own('fake', kind='tts', prepare=[[sys.executable, '-c', "open('{dir}/prepared', 'w').write('ok')"]],
    speak=[FAKE_TTS, '{wav}', '{text}', '{lang}', '{voice}'], voice='V1', voice_other='V2')
done = cli('use', 'fake')
check('② use of an engine not installed is refused, naming the install', done.returncode != 0
      and 'voice install fake' in done.stdout + done.stderr, done.stdout + done.stderr)
reset()
done = cli('install', 'fake')
record = json.loads(done.stdout) if done.returncode == 0 else {}
where = voice_engines.folder(home, 'fake')
check('② install runs its prepare step', (where / 'prepared').exists(), done.stdout + done.stderr)
check('② install checks it with one Korean line', (record.get('check') or {}).get('bytes', 0) > 100
      and any(e.get('text') == voice_engines.CHECK_LINE for e in events(1)), record)
check('② installed.json is written and the engine is chosen', (where / 'installed.json').exists()
      and section().get('tts') == 'fake' and record.get('selected') == {'tts': 'fake'}, (record, section()))

# ③ through the real Stop hook
reset()
hook('stop', STOP)
got = events(2)
said = [e for e in got if e['who'] == 'tts']
played = [e for e in got if e['who'] == 'player']
check('③ the chosen engine speaks the line, in Korean with its voice',
      len(said) == 1 and said[0]['text'] == '끝났어요. 설치를 마쳤습니다.' and said[0]['lang'] == 'ko'
      and said[0]['voice'] == 'V1', got)
check('③ the player plays the file it wrote', len(played) == 1 and played[0]['frames'], got)
check('③ say says nothing', not [e for e in got if e['who'] == 'say'], got)
check('③ the line files are cleaned up', not list((home / 'voice' / 'lines').glob('line.*')),
      list((home / 'voice' / 'lines').glob('*')))

# ⑪ the voice is the reading engine's: --voice sets it there, from its own list when it has one
before_say_voice = section().get('voice')


def with_voices(section_):
    section_['engines']['fake']['voices'] = ['V1', 'V3']
update_settings(store, with_voices, 'voice')
done = cli('--voice', 'v3')
shown = json.loads(done.stdout) if done.returncode == 0 else {}
check("⑪ --voice with an engine reading sets that engine's voice (its list, any case), not say's",
      done.returncode == 0 and section()['engines']['fake'].get('voice') == 'V3'
      and section().get('voice') == before_say_voice, (done.stdout + done.stderr, section()))
check("⑪ status names the engine's voice and its list, not say's", shown.get('korean_voice') == 'V3 (fake)'
      and shown.get('voice') == 'V3' and shown.get('voices') == ['V1', 'V3'], shown)
reset()
hook('stop', dict(STOP, session_id='e-v1'))
got = events(2)
check('⑪ the real Stop hook reads with it', [e['voice'] for e in got if e['who'] == 'tts'] == ['V3'], got)
done = cli('--voice', 'Yuna')
check('⑪ a voice not in its list is refused, naming the list, and nothing changes', done.returncode != 0
      and 'V1, V3' in done.stdout + done.stderr and section()['engines']['fake'].get('voice') == 'V3',
      done.stdout + done.stderr)
reset()
done = cli('say', '목소리 시험입니다.', '--voice', 'v1')
got = events(2)
check('⑪ voice say --voice tries another voice for one line and leaves the setting', done.returncode == 0
      and json.loads(done.stdout).get('voice') == 'V1' and [e['voice'] for e in got if e['who'] == 'tts'] == ['V1']
      and section()['engines']['fake'].get('voice') == 'V3', (done.stdout + done.stderr, got))
done = cli('voices')
check('⑪ voice voices lists the reading engine\'s voices by number, the one in use starred', done.returncode == 0
      and ' 1  V1' in done.stdout and '*  2  V3' in done.stdout and 'voice try 3' in done.stdout,
      done.stdout + done.stderr)
reset()
done = cli('try', '1 2')
got = events(4)
check('⑪ voice try 1 2 reads a line in each, in that order, and leaves the setting', done.returncode == 0
      and [(e['voice'], e['text'][:2]) for e in got if e['who'] == 'tts'] == [('V1', '1번'), ('V3', '2번')]
      and section()['engines']['fake'].get('voice') == 'V3', (done.stdout + done.stderr, got))
done = cli('try', '9')
check('⑪ voice try of a number it does not have is refused, listing them', done.returncode != 0
      and '1 V1, 2 V3' in done.stdout + done.stderr, done.stdout + done.stderr)
done = cli('--voice', '1')
check('⑪ --voice takes its number too (1 = V1)', done.returncode == 0
      and section()['engines']['fake'].get('voice') == 'V1', section())
done = cli('--voice', '')
check('⑪ "" removes the voice it was given, the engine\'s other keys kept', done.returncode == 0
      and 'voice' not in section()['engines']['fake'] and section()['engines']['fake'].get('speak'), section())


def reading(name):
    def apply(section_):
        section_['tts'] = name
    update_settings(store, apply, 'voice')
reading('supertonic')                                  # a listed engine: its voice is set beside its listing
done = cli('--voice', 'f3')
check('⑪ a listed engine (supertonic): --voice f3 is kept as F3 beside it, its listing untouched', done.returncode == 0
      and section()['engines'].get('supertonic') == {'voice': 'F3'}
      and voice_engines.catalog(store)['supertonic']['voice'] == 'F3'
      and voice_engines.ENGINES['supertonic']['voice'] == 'F1', (done.stdout + done.stderr, section()))
done = cli('--voice', '')
check('⑪ and "" goes back to its own voice (F1), leaving nothing behind', done.returncode == 0
      and 'supertonic' not in section()['engines'] and voice_engines.catalog(store)['supertonic']['voice'] == 'F1',
      section())
reading('fake')

# ④ never silence
reset()
hook('stop', dict(STOP, session_id='e-2'), FAKE_TTS_FAIL='1')
got = events(2)
check('④ the engine failing: say reads the line', [e['text'] for e in got if e['who'] == 'say'] == ['끝났어요. 설치를 마쳤습니다.']
      and not [e for e in got if e['who'] == 'player'], got)
check('④ and the failure is noted in hooks.log', 'fake did not speak' in (home / 'hooks.log').read_text())
shutil.move(str(where), str(WORK / 'fake-away'))
reset()
hook('stop', dict(STOP, session_id='e-3'))
got = events(1)
check('④ the engine folder gone: say reads the line', [e['who'] for e in got] == ['say'], got)
shutil.move(str(WORK / 'fake-away'), str(where))

# ⑤ an engine that sends out
own('cloud', kind='tts', sends_out='a cloud', speak=[FAKE_TTS, '{wav}', '{text}', '{lang}', '{voice}'], voice='C1')
done = cli('use', 'cloud')
check('⑤ refused without --allow-remote, naming where it sends', done.returncode != 0
      and 'a cloud' in done.stdout + done.stderr and section().get('tts') == 'fake', done.stdout + done.stderr)
done = cli('use', 'cloud', '--allow-remote')
check('⑤ chosen with --allow-remote, the consent recorded', done.returncode == 0 and section().get('tts') == 'cloud'
      and 'cloud' in (section().get('remote_ok') or []), done.stdout + done.stderr)


def no_consent(section_):
    section_['remote_ok'] = []
update_settings(store, no_consent, 'voice')
reset()
hook('stop', dict(STOP, session_id='e-4'))
got = events(1)
check('⑤ set by hand without the consent it is not used: say reads', [e['who'] for e in got] == ['say'], got)
cli('use', 'fake')

# ⑥ remove
done = cli('remove', 'fake')
check('⑥ remove deletes the folder and say speaks again', done.returncode == 0 and not where.exists()
      and section().get('tts') is None and json.loads(done.stdout)['now'] == {'tts': 'say'}, done.stdout + done.stderr)
done = cli('--voice', 'Flo')
check("⑪ control: with say reading, --voice sets say's voice", done.returncode == 0 and section().get('voice') == 'Flo'
      and json.loads(done.stdout).get('voice') == 'Flo' and 'say_if_it_fails' not in json.loads(done.stdout),
      done.stdout + done.stderr)
cli('--voice', '')
check('⑪ control: and "" removes it', section().get('voice') is None, section())
done = cli('remove', 'say')
check('⑥ say cannot be removed', done.returncode != 0 and 'built in' in done.stdout + done.stderr)
done = cli('use', 'nothing-like-it')
check('⑥ an unknown name lists the others', done.returncode != 0 and 'supertonic' in done.stdout + done.stderr)

# ⑦ the switch
fresh = Store(WORK / 'switch')


def state(session='s1'):
    got = voice.effective(fresh, session)
    return got['mode'], got['mode_source'], got['setting']


check('⑦ built in: auto, following /voice on', state() == ('on', 'claude /voice', 'auto'), state())
slash_voice(False)
check('⑦ auto with /voice off: silent', state() == ('off', 'claude /voice', 'auto'), state())
voice.configure(fresh, 'global', mode='on')
check('⑦ on: Orbit speaks with /voice off', state() == ('on', 'global', 'on'), state())
slash_voice(True)
voice.configure(fresh, 'global', mode='off')
check('⑦ off: silent with /voice on (only /voice)', state() == ('off', 'global', 'off'), state())
voice.configure(fresh, 'global', mode='auto')
check('⑦ auto again: follows /voice', state() == ('on', 'claude /voice', 'auto'), state())

# ⑧ said through the real prompt hook
cli('install', 'fake')
for prompt, want, heard_line in (('올빗 음성 꺼 줘', 'off', voice.SAID_ON_CHANGE['off']),
                                 ('올빗 음성 켜', 'on', voice.SAID_ON_CHANGE['on']),
                                 ('음성 자동으로.', 'auto', voice.SAID_ON_CHANGE['auto'])):
    reset()
    done = hook('prompt', {'session_id': 'p-1', 'cwd': str(WORK), 'prompt': prompt})
    answer = json.loads(done.stdout or '{}')
    got = events(2)
    check('⑧ "%s": Orbit answers it, the prompt goes no further' % prompt, answer.get('decision') == 'block'
          and ('voice %s' % want) in answer.get('reason', ''), done.stdout + done.stderr)
    check('⑧ "%s": set for every session' % prompt, section().get('mode') == want, section())
    check('⑧ "%s": said aloud (the off too)' % prompt, [e['text'] for e in got if e['who'] == 'tts'] == [heard_line], got)
reset()
hook('prompt', {'session_id': 'p-1', 'cwd': str(WORK), 'prompt': '올빗 음성 꺼'})
events(2)
reset()
hook('stop', dict(STOP, session_id='e-5'))
time.sleep(2.5)
check('⑧ after "올빗 음성 꺼" a finished turn says nothing', not LOG.exists() or not LOG.read_text().strip(),
      LOG.read_text() if LOG.exists() else '')
for prompt in ('음성 파일 꺼내 줘', '올빗 음성 꺼 주고 나서 테스트도 돌려 줘'):
    done = hook('prompt', {'session_id': 'p-2', 'cwd': str(WORK), 'prompt': prompt})
    answer = json.loads(done.stdout) if done.stdout.strip().startswith('{') else {}
    check('⑧ control: "%s" goes on to the model' % prompt, answer.get('decision') != 'block'
          and section().get('mode') == 'off', done.stdout)
cli('auto', '--global')

# ⑨ a Bluetooth lead-in
line = WORK / 'line.wav'
with wave.open(str(line), 'wb') as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(16000)
    w.writeframes(b'\x01\x00' * 1600)
padded = voice.lead_in(line, 700)
with wave.open(str(padded), 'rb') as w:
    frames = w.getnframes()
check('⑨ a WAV line starts after 0.7 s of silence', frames == 1600 + 16000 * 7 // 10, frames)
mp3 = WORK / 'line.mp3'
mp3.write_bytes(b'ID3' + b'\x00' * 200)
check('⑨ an mp3 is played as it is', voice.lead_in(mp3, 700) == mp3)

# ⑩ listening
run = {'name': 'fake-stt', 'argv': [FAKE_STT, '{audio}', '{out}'], 'env': {}}
heard_text = voice_engines.transcribe(run, WORK / 'spoken.wav', True, WORK / 'stt')
check('⑩ a listening engine writes what was said', heard_text == '루미 위젯으로 옮겨 줘', heard_text)
try:
    voice_engines.transcribe(dict(run, env={'FAKE_STT_FAIL': '1'}), WORK / 'spoken.wav', True, WORK / 'stt2')
    failed = False
except RuntimeError as error:
    failed = 'fake-stt failed' in str(error)
check('⑩ control: one that fails says so', failed)
FAKE_STT_JSON = script(WORK / 'fake-stt-json', '''
import json, os, sys
audio, out = sys.argv[1:3]
said, chance = os.environ.get('FAKE_STT_SAID', '감사합니다.'), float(os.environ.get('FAKE_STT_PROB', '0.18'))
words = [{'word': ' ' + w, 'probability': chance} for w in said.split()]
json.dump({'text': ' ' + said, 'segments': [{'text': ' ' + said, 'no_speech_prob': 0.0, 'words': words}]},
          open(os.path.join(out, os.path.splitext(os.path.basename(audio))[0] + '.json'), 'w'), ensure_ascii=False)
''')
run_json = {'name': 'fake-json', 'argv': [FAKE_STT_JSON, '{audio}', '{out}'], 'env': {}}
details = {}
heard_text = voice_engines.transcribe(run_json, WORK / 'noise.wav', True, WORK / 'stt3', details=details)
check('⑩ every word below the floor (a noise written as "감사합니다." at 0.18): nothing heard, what it wrote noted',
      heard_text == '' and details.get('dropped') == '감사합니다.', (heard_text, details))
details = {}
heard_text = voice_engines.transcribe(dict(run_json, env={'FAKE_STT_PROB': '1.0'}), WORK / 'said.wav', True,
                                      WORK / 'stt4', details=details)
check('⑩ control: the same words said (1.00) are kept', heard_text == '감사합니다.' and not details, (heard_text, details))
heard_text = voice_engines.transcribe(dict(run_json, env={'FAKE_STT_SAID': '루미 위젯으로 옮겨줘.', 'FAKE_STT_PROB': '0.9'}),
                                      WORK / 'move.wav', True, WORK / 'stt5')
check('⑩ control: a short command said is kept', heard_text == '루미 위젯으로 옮겨줘.', heard_text)
check('⑩ whisper writes JSON with word probabilities',
      '--word-timestamps' in voice_engines.ENGINES['whisper']['transcribe']
      and 'json' in voice_engines.ENGINES['whisper']['transcribe'])

# ⑫ fetched once, then on this Mac only
PROBE = script(WORK / 'probe-tts', '''
import json, os, sys, wave
out = sys.argv[1]
with open(os.environ['FAKE_LOG'], 'a') as log:
    log.write(json.dumps({'who': 'probe', 'offline': os.environ.get('HF_HUB_OFFLINE')}) + '\\n')
if os.environ.get('PROBE_GONE'):
    sys.stderr.write('LocalEntryNotFoundError: Cannot find an appropriate cached snapshot folder for the specified '
                     'revision on the local disk and outgoing traffic has been disabled.\\n')
    sys.exit(1)
with wave.open(out, 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b'\\x01\\x00' * 1600)
''')
own('probe', kind='tts', speak=[PROBE, '{wav}', '{text}'],
    prepare=[[sys.executable, '-c', "import os; open('{dir}/prepare-env', 'w').write(os.environ.get('HF_HUB_OFFLINE') "
              "or 'online')"]])
reset()
done = cli('install', 'probe')
probe_dir = voice_engines.folder(home, 'probe')
check('⑫ install is where it fetches: its prepare step runs online', done.returncode == 0
      and (probe_dir / 'prepare-env').read_text() == 'online', done.stdout + done.stderr)
got = events(1)
check('⑫ and its check runs offline, as every use does (a model not all fetched fails here, not later)',
      [e.get('offline') for e in got if e['who'] == 'probe'] == ['1'], got)
reset()
hook('stop', dict(STOP, session_id='e-12'))
got = events(2)
check('⑫ the real Stop hook reads with it offline', [e.get('offline') for e in got if e['who'] == 'probe'] == ['1'],
      got)
reset()
hook('stop', dict(STOP, session_id='e-13'), PROBE_GONE='1')
got = events(2)
check('⑫ its model gone: say reads the line (nothing fetched)', [e['who'] for e in got if e['who'] == 'say'] == ['say'],
      got)
check('⑫ and hooks.log names the missing model and the install', 'has no model on this Mac' in
      (home / 'hooks.log').read_text() and 'voice install probe' in (home / 'hooks.log').read_text())
cli('remove', 'probe')
for name in ('supertonic', 'whisper'):
    env = voice_engines._run_env(home, name, voice_engines.ENGINES[name])
    check('⑫ %s runs offline, its Hugging Face files in its own folder (voice remove leaves nothing)' % name,
          env.get('HF_HUB_OFFLINE') == '1' and env.get('HF_HOME', '').startswith(str(voice_engines.folder(home, name))),
          env)
GONE_STT = script(WORK / 'gone-stt', '''
import sys
sys.stderr.write('LocalEntryNotFoundError: Cannot find an appropriate cached snapshot folder for the specified revision '
                 'on the local disk and outgoing traffic has been disabled.\\n')
sys.exit(1)
''')
caught = []
for argv in ([GONE_STT, '{audio}', '{out}'], [FAKE_STT, '{audio}', '{out}']):
    try:
        voice_engines.transcribe({'name': 'whisper', 'argv': argv, 'env': {'FAKE_STT_FAIL': '1'}}, WORK / 'spoken.wav',
                                 True, WORK / 'stt7')
        caught.append(None)
    except RuntimeError as error:
        caught.append(error)
check('⑫ a listening engine without its model: ModelMissing, naming the engine and the install',
      isinstance(caught[0], voice_engines.ModelMissing) and caught[0].engine == 'whisper'
      and 'voice install whisper' in str(caught[0]), repr(caught[0]))
check('⑫ control: another failure is not called a missing model', isinstance(caught[1], RuntimeError)
      and not isinstance(caught[1], voice_engines.ModelMissing), repr(caught[1]))

# the real round trip, when a home with them installed is named
REAL = os.environ.get('ORBIT_VOICE_REAL_HOME')
if REAL:
    real = Store(Path(REAL))
    specs = voice_engines.catalog(real)
    speak = dict(voice_engines.runner(real, 'tts') or {})
    listen = dict(voice_engines.runner(real, 'stt') or {})
    if speak.get('name') == 'supertonic' and listen.get('name') == 'whisper':
        sentence = '루미 위젯 세션이 답을 기다려요. 92번 PR을 머지하고 설치할까요?'
        started = time.time()
        out = voice_engines.render(speak, sentence, True, WORK / 'real')
        spoke = time.time() - started
        started = time.time()
        back = voice_engines.transcribe(listen, out, True, WORK / 'real')
        import difflib
        alike = difflib.SequenceMatcher(None, back, sentence).ratio()
        check('real: supertonic says it (%.1f s) and whisper writes it back (%.1f s), %.0f%% alike: %s'
              % (spoke, time.time() - started, alike * 100, back), alike >= 0.85, back)
        import random
        noise = WORK / 'real' / 'pink.wav'
        rows, total, frames = [0.0] * 8, 0.0, bytearray()
        random.seed(7)
        for i in range(16000 * 6):                     # pink noise (Voss): a room, no words
            k = (i & -i).bit_length() % 8 if i else 0
            total -= rows[k]
            rows[k] = random.uniform(-1, 1)
            total += rows[k]
            frames += int(max(-1.0, min(1.0, total / 8)) * 650).to_bytes(2, 'little', signed=True)
        with wave.open(str(noise), 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(bytes(frames))
        details = {}
        back = voice_engines.transcribe(listen, noise, True, WORK / 'real', details=details)
        check('real: 6 s of pink noise is not written as words (dropped: %r)' % details.get('dropped'), back == '',
              (back, details))
        thanks = voice_engines.render(speak, '감사합니다.', True, WORK / 'real')
        back = voice_engines.transcribe(listen, thanks, True, WORK / 'real')
        check('real: control: "감사합니다." said is kept: %s' % back, '감사합니다' in back, back)
    else:
        check('real: supertonic and whisper chosen in ORBIT_VOICE_REAL_HOME', False, (speak, listen))

print()
print('all passed' if not FAILED else '%d failed: %s' % (len(FAILED), '; '.join(FAILED)))
sys.exit(1 if FAILED else 0)
