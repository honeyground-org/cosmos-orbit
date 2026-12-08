"""One shortcut, anywhere on the Mac, that calls Orbit's listening (listen.py): pressed and let go.

    cosmos-orbit voice hotkey on [--key option+space] | off | status

Two keys, option+space, built in (the user, 2026-12-04: "ctrl+shift+space -> 너무 키가 복잡해. 키를 2개로 하는 방법을
만들자"): ctrl+space is macOS's input source switch (한/영) and cmd+space is Spotlight; option+space is neither.

A login item (launchd, ~/Library/LaunchAgents/com.cosmos-orbit.hotkey.plist) registers the keys with Carbon's
RegisterEventHotKey: the system matches them and tells only this process, both the press and the release, with no
Accessibility or Input Monitoring permission (nothing else typed is seen). Measured 2026-12-03 on macOS 27.2 with the
system's Python 3.9: a process running only Carbon's event loop got no events; with NSApplication's run loop it got
the press (kind 5) and the release (kind 6) of ctrl+option+cmd+F19 sent by System Events.

A press starts `cosmos-orbit listen` in the way set then (voice listen auto|hold|listen|continuous, read at each
press). Auto, built in, is the press itself choosing (the user: "중간에 버튼으로 듣기 모드, 계속 대화 모드 등을 할 수
있도록", "이것보다 더 간단한 방법이 있으면 좋고"): a short tap listens once, until the words end; held, it listens while
held; two taps start the conversation (continuous), and one press ends whatever listens. Hold: the release ends the
recording (a tap listens on). Listen: it ends by itself when the words end; a second press ends it at once.
Continuous: it listens on, turn after turn, until a second press (or "그만 들어"). The end is a stop file the
listening reads (listen.stop_file), not a signal: a release that comes before the listening is ready cannot kill it,
and what it says tells the listening how to end ('let go', 'tap', 'cancel', 'stop'). Whether a press was a tap is
timed here, on the keys, not by the seconds of sound recorded: the listening opens the microphone a moment after the
press. A press while a listening still records (listen.recording_file), or is still starting, starts no second one.
"""
import ctypes
import json
import os
from pathlib import Path
import plistlib
import signal
import subprocess
import sys
import time

LABEL = 'com.cosmos-orbit.hotkey'
BUILT_IN_KEY = 'option+space'
HOLD_TAP = 0.4                               # a press let go sooner than this is a tap (listen.HOLD_TAP)
DOUBLE_TAP = 0.5                             # auto: a second press this soon after a tap's press: the conversation
REPEAT = 1.0                                 # a press this soon after the last, not let go between: the key repeating
STARTING = 3.0                               # a listening this young may not have opened the microphone yet
PRESSED, RELEASED = 5, 6                     # kEventHotKeyPressed, kEventHotKeyReleased
TAKEN, INVALID = -9878, -9879                # eventHotKeyExistsErr, eventHotKeyInvalidErr
MODIFIERS = {'cmd': 0x100, 'command': 0x100, 'shift': 0x200, 'option': 0x800, 'opt': 0x800, 'alt': 0x800,
             'ctrl': 0x1000, 'control': 0x1000}
NAMES = {0x1000: 'ctrl', 0x800: 'option', 0x200: 'shift', 0x100: 'cmd'}
KEYS = dict(zip('asdfhgzxcv', range(10)), b=11, q=12, w=13, e=14, r=15, y=16, t=17, o=31, u=32, i=34, p=35, l=37,
            j=38, k=40, n=45, m=46, space=49, tab=48, escape=53, esc=53, grave=50, comma=43, period=47, slash=44,
            semicolon=41, f1=122, f2=120, f3=99, f4=118, f5=96, f6=97, f7=98, f8=100, f9=101, f10=109, f11=103,
            f12=111, f13=105, f14=107, f15=113, f16=106, f17=64, f18=79, f19=80, f20=90)
KEYS.update({'1': 18, '2': 19, '3': 20, '4': 21, '5': 23, '6': 22, '7': 26, '8': 28, '9': 25, '0': 29})
ALONE = ('f13', 'f14', 'f15', 'f16', 'f17', 'f18', 'f19', 'f20')   # keys no one types: allowed without a modifier


def parse(spec):
    """'option+space' → (key code, Carbon modifier mask, the spec written the one way). Raises ValueError."""
    parts = [p.strip().lower() for p in str(spec or '').replace('-', '+').split('+') if p.strip()]
    if not parts:
        raise ValueError('A shortcut is keys joined by +, like option+space')
    *mods, key = parts
    if key not in KEYS:
        raise ValueError('Unknown key %r (a-z, 0-9, space, tab, escape, f1-f20, …)' % key)
    mask = 0
    for mod in mods:
        if mod not in MODIFIERS:
            raise ValueError('Unknown modifier %r (ctrl, option, shift, cmd)' % mod)
        mask |= MODIFIERS[mod]
    if not mask and key not in ALONE:
        raise ValueError('A shortcut needs ctrl, option, shift or cmd (or one of f13-f20 alone): %r would take '
                         'that key from everything you type' % key)
    return KEYS[key], mask, '+'.join([NAMES[bit] for bit in sorted(NAMES, reverse=True) if mask & bit] + [key])


class Trigger:
    """What the press and the release do. start(how) → pid; stop(pid, why) asks it to end, why telling how: 'let go'
    (a hold let go: ends now), 'tap' (let go so soon it was a tap: listens on until the words end), 'cancel' (ends
    with nothing written down or sent), 'stop' (a press: ends now, what was said is done); recording(pid) says whether
    it still records (or is still starting); how() is the way set now; clock() is seconds.

    auto: every press starts a hold, so no word is lost while it is decided; let go within HOLD_TAP it was a tap and
    listens on until the words end; a second press within DOUBLE_TAP of that tap's press is a double tap, which
    cancels the tap's listening and starts the conversation; any other press while something listens ends it."""

    def __init__(self, start, stop, recording, how, clock=time.monotonic):
        self._start, self._stop, self._recording, self._how, self._clock = start, stop, recording, how, clock
        self.pid = None
        self.how = None                               # the way of the listening started last (auto, hold, …)
        self.down = False                             # a press not let go yet
        self.pressed_at = None                        # when that press (or its last repeat) came
        self.held_from = None                         # when the press that started the listening came
        self.tapped = None                            # auto: when the press of the last tap came

    def pressed(self):
        now = self._clock()
        if self.down and self.pressed_at is not None and now - self.pressed_at < REPEAT:
            self.pressed_at = now
            return 'busy'                             # the key repeating while held: nothing new
        self.down, self.pressed_at = True, now        # (a release that never came is forgotten after REPEAT)
        tapped, self.tapped, self.held_from = self.tapped, None, None
        if self.pid and self._recording(self.pid):
            if self.how == 'auto' and tapped is not None and now - tapped <= DOUBLE_TAP:
                self._stop(self.pid, 'cancel')
                self.how, self.pid = 'continuous', self._start('continuous')
                return 'conversation'
            self._stop(self.pid, 'stop')
            return 'stopped'
        self.how = self._how()
        self.held_from = now
        self.pid = self._start('hold' if self.how == 'auto' else self.how)
        return 'started'

    def released(self):
        now = self._clock()
        held_from, self.down, self.held_from = self.held_from, False, None
        if held_from is None or self.how not in ('auto', 'hold', 'walkie') or not (self.pid and self._recording(self.pid)):
            return None
        if self.how != 'walkie' and now - held_from < HOLD_TAP:
            self.tapped = held_from if self.how == 'auto' else None
            self._stop(self.pid, 'tap')
            return 'tap'
        self._stop(self.pid, 'let go')
        return 'stopped'


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def trigger_for(home, program, env, log):
    """The Trigger the login item runs: listen.py's files under home, `cosmos-orbit listen` started detached."""
    from . import listen
    from .store import Store

    born = {}

    def start(how):
        with open(str(log), 'ab') as out:
            pid = subprocess.Popen(list(program) + ['--home', str(home), 'listen', '--how', how, '--from-hotkey'],
                                   stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True,
                                   env=dict(os.environ, **env)).pid
        born[pid] = time.monotonic()
        return pid

    def stop(pid, why='let go'):
        path = listen.stop_file(home, pid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(why)

    def recording(pid):                               # a double tap can come before the microphone is open
        return _alive(pid) and (listen.recording_file(home, pid).exists()
                                or time.monotonic() - born.get(pid, -STARTING) < STARTING)

    def how():
        try:
            return listen.how_now(Store(home))
        except Exception:  # noqa: BLE001 - a broken settings file still listens
            return listen.BUILT_IN_HOW
    return Trigger(start, stop, recording, how)


def status_file(home):
    return Path(home) / 'voice' / 'hotkey.json'


SAID_KEYS = {'ctrl': '컨트롤', 'option': '옵션', 'shift': '시프트', 'cmd': '커맨드', 'space': '스페이스', 'tab': '탭',
             'escape': '이스케이프'}


def said_key(spec):
    """The keys as they are said: 'option+space' → '옵션 스페이스'."""
    return ' '.join(SAID_KEYS.get(part, part.upper()) for part in str(spec).split('+'))


def refused(home, spec, why, say=None):
    """The keys not taken: noted for `voice hotkey status` and said aloud, since a login item started at login has
    no terminal to print to. Returns the line said."""
    _note(home, key=spec, registered=False, error=why)
    line = ('단축키 %s는 다른 앱이 이미 쓰고 있어서 올빗 듣기에 쓰지 못했어요. 다른 키를 골라 주세요.' % said_key(spec)
            if why.startswith('another app') else '단축키 %s는 쓸 수 없는 키예요.' % said_key(spec))
    if say is None:
        from . import voice
        from .store import Store
        store = Store(home)
        try:
            voice.announce(store, line)
        finally:
            store.close()
    else:
        say(line)
    return line


def _note(home, **fields):
    path = status_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields.update(pid=os.getpid(), at=time.strftime('%Y-%m-%dT%H:%M:%S%z'))
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(fields, ensure_ascii=False))
    os.replace(str(temporary), str(path))


def run(home, key, program, env=None, log=None):
    """The login item: register the keys, then serve presses until it is stopped. Exits 0 when the keys are taken
    by another app (launchd does not start it again for that), 1 off macOS."""
    if sys.platform != 'darwin':
        print('the shortcut is for macOS', file=sys.stderr)
        return 1
    code, mask, spec = parse(key)
    log = log or Path(home) / 'logs' / 'listen.log'
    Path(log).parent.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)       # each listening is reaped by the system, none is waited for
    trigger = trigger_for(home, program, env or {}, log)
    carbon = ctypes.CDLL('/System/Library/Frameworks/Carbon.framework/Carbon')
    ctypes.CDLL('/System/Library/Frameworks/AppKit.framework/AppKit')
    objc = ctypes.CDLL('/usr/lib/libobjc.A.dylib')
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]

    def message(target, selector, *args, restype=ctypes.c_void_p, argtypes=()):
        send = objc.objc_msgSend
        send.restype = restype
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + list(argtypes)
        return send(target, objc.sel_registerName(selector), *args)

    class HotKeyID(ctypes.Structure):
        _fields_ = [('signature', ctypes.c_uint32), ('id', ctypes.c_uint32)]

    class TypeSpec(ctypes.Structure):
        _fields_ = [('eventClass', ctypes.c_uint32), ('eventKind', ctypes.c_uint32)]
    handler_type = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    carbon.GetEventKind.restype = ctypes.c_uint32
    carbon.GetEventKind.argtypes = [ctypes.c_void_p]
    carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
    carbon.InstallEventHandler.argtypes = [ctypes.c_void_p, handler_type, ctypes.c_uint32, ctypes.POINTER(TypeSpec),
                                           ctypes.c_void_p, ctypes.c_void_p]
    carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, HotKeyID, ctypes.c_void_p,
                                           ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]

    def on_key(_next, event, _data):
        kind = carbon.GetEventKind(event)
        try:
            what = trigger.pressed() if kind == PRESSED else trigger.released() if kind == RELEASED else None
            if what:
                print('%s %s %s (pid %s)' % (time.strftime('%H:%M:%S'), 'press' if kind == PRESSED else 'release',
                                             what, trigger.pid), flush=True)
        except Exception as error:  # noqa: BLE001 - one bad press never stops the shortcut
            print('shortcut error: %r' % error, flush=True)
        return 0
    handler = handler_type(on_key)
    app = message(objc.objc_getClass(b'NSApplication'), b'sharedApplication')
    message(app, b'setActivationPolicy:', 2, restype=ctypes.c_bool, argtypes=[ctypes.c_long])   # no Dock icon
    target = carbon.GetApplicationEventTarget()
    kinds = (TypeSpec * 2)(TypeSpec(int.from_bytes(b'keyb', 'big'), PRESSED),
                           TypeSpec(int.from_bytes(b'keyb', 'big'), RELEASED))
    installed = carbon.InstallEventHandler(target, handler, 2, kinds, None, None)
    ref = ctypes.c_void_p()
    registered = carbon.RegisterEventHotKey(code, mask, HotKeyID(int.from_bytes(b'ORBT', 'big'), 1), target, 0,
                                            ctypes.byref(ref)) if installed == 0 else installed
    if registered != 0:
        why = {TAKEN: 'another app already uses %s' % spec, INVALID: '%s cannot be a shortcut' % spec}.get(
            registered, 'Carbon error %s' % registered)
        print('shortcut not registered: ' + why, file=sys.stderr, flush=True)
        try:
            refused(home, spec, why)
        except Exception as error:  # noqa: BLE001 - the status file is what matters; the voice may be off
            _note(home, key=spec, registered=False, error=why)
            print('not said: %r' % error, file=sys.stderr, flush=True)
        return 0
    _note(home, key=spec, registered=True)
    print('%s listening for %s' % (time.strftime('%H:%M:%S'), spec), flush=True)
    from .listen import watch_selection
    import threading
    threading.Thread(target=watch_selection, args=(home, dict(os.environ, **(env or {}))), daemon=True).start()
    message(app, b'run', restype=None)
    return 0


# ------------------------------------------------------------------------------------------------- the login item

def _plist():
    return Path.home() / 'Library' / 'LaunchAgents' / (LABEL + '.plist')


def _settings_key(store):
    from .continuity import read_settings
    section = (read_settings(store)[0] or {}).get('voice')
    return (section if isinstance(section, dict) else {}).get('hotkey') or BUILT_IN_KEY


def install(store, key=None, environ=None):
    """Write and load the login item (again: it then runs the installed code and the key given)."""
    from . import service
    from .continuity import update_settings
    if sys.platform != 'darwin':
        raise ValueError('The shortcut is for macOS (Carbon hot keys)')
    env = os.environ if environ is None else environ
    _, _, spec = parse(key or _settings_key(store))
    update_settings(store, lambda section: section.__setitem__('hotkey', spec), 'voice')
    program, extra = service._program()
    log = Path(store.home) / 'logs' / 'hotkey.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    definition = {'Label': LABEL, 'ProgramArguments': list(program) + ['--home', str(store.home), 'voice', 'hotkey',
                                                                       'run'],
                  'RunAtLoad': True, 'KeepAlive': {'SuccessfulExit': False}, 'ThrottleInterval': 10,
                  'StandardOutPath': str(log), 'StandardErrorPath': str(log), 'ProcessType': 'Interactive',
                  'EnvironmentVariables': dict(extra, PATH=env.get('PATH') or '/usr/bin:/bin:/usr/sbin:/sbin')}
    path = _plist()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('wb') as handle:
        plistlib.dump(definition, handle)
    os.replace(str(temporary), str(path))
    try:
        status_file(store.home).unlink()
    except OSError:
        pass
    service._launchd_bootout(LABEL)
    service._launchd_bootstrap(path)
    for _ in range(30):                               # the item says whether the keys were its own
        if status_file(store.home).exists():
            break
        time.sleep(.1)
    return status(store)


def uninstall(store):
    """Off: the login item stopped and gone, then every listening it started ended without sending anything (a
    conversation started by a double tap would otherwise keep the microphone with no key left to end it)."""
    from . import listen, service
    removed = service._launchd_bootout(LABEL) if sys.platform == 'darwin' else False
    try:
        _plist().unlink()
        removed = True
    except OSError:
        pass
    return dict({'hotkey': 'off', 'removed': removed}, **listen.end_all(store.home))


def ours(store):
    """Whether the login item there is this home's (its --home), not another Orbit home's on the same Mac."""
    try:
        with _plist().open('rb') as handle:
            argv = [str(part) for part in plistlib.load(handle).get('ProgramArguments') or []]
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False
    here = Path(store.home).expanduser().resolve()
    return any(argv[i] == '--home' and Path(argv[i + 1]).expanduser().resolve() == here for i in range(len(argv) - 1))


def release(store):
    """This home's shortcut turned off (voice remove of the listening engine): what uninstall did, None if none."""
    return uninstall(store) if sys.platform == 'darwin' and ours(store) else None


def status(store):
    from . import listen
    result = {'hotkey': 'off', 'key': _settings_key(store), 'listen': listen.how_now(store)}
    if sys.platform != 'darwin':
        return dict(result, note='the shortcut is for macOS')
    if _plist().exists():
        from . import service
        loaded = service._launchd_loaded(LABEL)
        result.update(hotkey='on', file=str(_plist()), state=(loaded or {}).get('state', 'not loaded'),
                      pid=(loaded or {}).get('pid'))
        try:
            noted = json.loads(status_file(store.home).read_text())
        except (OSError, ValueError):
            noted = {}
        if noted:
            result['registered'] = noted.get('registered')
            if noted.get('error'):
                result['error'] = noted['error']
    return result
