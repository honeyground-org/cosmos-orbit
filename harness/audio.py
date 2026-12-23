"""Where speech is heard, and whether someone has started to talk: macOS Core Audio, read through ctypes.

The user, 2026-12-03: "음성의 경우 명령을 블루투스 이어폰을 사용하는 경우도 잘 동작이 되어야 해." What a Bluetooth earphone
changes, each read here and acted on in voice.py:
  - an earphone that has been quiet takes a moment to wake, and the first words of a reading are lost (voice.py puts
    a lead-in of silence before them);
  - taken out or disconnected, the sound moves to the Mac's speakers: what was meant for the earphone is not read out
    to the room (it stops);
  - its microphone opening (Claude Code's /voice, the Mac's dictation) switches the earphone to its call profile, and
    the reading would talk over the command: the reading stops, and what waits its turn starts once the microphone
    closes.
Nothing to install: the system's own Core Audio through ctypes, a few microseconds a read (measured 2026-12-03 on
macOS 27.2: the default output and input with their transport, and Core Audio's per-process objects that say which
process has the microphone running, kAudioProcessPropertyIsRunningInput). Anywhere else (Linux, no framework, a
failed read) every answer is None and speech goes on as before.
"""
import ctypes
import os
import struct
import subprocess
import sys

TRANSPORTS = {'blue': 'bluetooth', 'blea': 'bluetooth-le', 'bltn': 'built-in', 'usb ': 'usb', 'hdmi': 'hdmi',
              'dprt': 'displayport', 'airp': 'airplay', 'virt': 'virtual', 'grup': 'aggregate', 'ccwd': 'continuity',
              'thun': 'thunderbolt', 'pci ': 'pci', 'fwre': 'firewire', 'avb ': 'avb', 'unkn': 'unknown'}
WIRELESS = ('bluetooth', 'bluetooth-le')
SYSTEM = 1                                  # kAudioObjectSystemObject
UTF8 = 0x08000100                           # kCFStringEncodingUTF8
_LIBS = []


class _Address(ctypes.Structure):
    _fields_ = [('selector', ctypes.c_uint32), ('scope', ctypes.c_uint32), ('element', ctypes.c_uint32)]


def _code(text):
    return struct.unpack('>I', text.encode('latin-1'))[0]


def _libs():
    """(CoreAudio, CoreFoundation), or None off macOS or when they cannot be loaded."""
    if not _LIBS:
        found = None
        if sys.platform == 'darwin':
            try:
                audio = ctypes.cdll.LoadLibrary('/System/Library/Frameworks/CoreAudio.framework/CoreAudio')
                found_cf = ctypes.cdll.LoadLibrary('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
                audio.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_uint32,
                                                             ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
                                                             ctypes.c_void_p]
                audio.AudioObjectGetPropertyData.restype = ctypes.c_int32
                audio.AudioObjectGetPropertyDataSize.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address),
                                                                 ctypes.c_uint32, ctypes.c_void_p,
                                                                 ctypes.POINTER(ctypes.c_uint32)]
                audio.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
                found_cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long,
                                                        ctypes.c_uint32]
                found_cf.CFStringGetCString.restype = ctypes.c_bool
                found_cf.CFRelease.argtypes = [ctypes.c_void_p]
                found = (audio, found_cf)
            except (OSError, AttributeError):
                found = None
        _LIBS.append(found)
    return _LIBS[0]


def _address(selector):
    return _Address(_code(selector), _code('glob'), 0)


def _number(libs, thing, selector):
    value, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
    address = _address(selector)
    failed = libs[0].AudioObjectGetPropertyData(thing, ctypes.byref(address), 0, None, ctypes.byref(size),
                                                ctypes.byref(value))
    return None if failed else value.value


def _text(libs, thing, selector):
    value, size = ctypes.c_void_p(), ctypes.c_uint32(ctypes.sizeof(ctypes.c_void_p))
    address = _address(selector)
    if libs[0].AudioObjectGetPropertyData(thing, ctypes.byref(address), 0, None, ctypes.byref(size),
                                          ctypes.byref(value)) or not value.value:
        return None
    try:
        buffer = ctypes.create_string_buffer(1024)
        ok = libs[1].CFStringGetCString(value, buffer, 1024, UTF8)
        return buffer.value.decode('utf-8', 'replace') if ok else None
    finally:
        libs[1].CFRelease(value)


def _list(libs, thing, selector):
    size = ctypes.c_uint32(0)
    address = _address(selector)
    if libs[0].AudioObjectGetPropertyDataSize(thing, ctypes.byref(address), 0, None, ctypes.byref(size)):
        return None
    count = size.value // 4
    items = (ctypes.c_uint32 * max(count, 1))()
    if libs[0].AudioObjectGetPropertyData(thing, ctypes.byref(address), 0, None, ctypes.byref(size), items):
        return None
    return list(items)[:size.value // 4]


def device(kind='output'):
    """{'id', 'name', 'transport' ('bluetooth', 'built-in', 'usb', …)} of the default output (or 'input') device, or
    None when it cannot be read."""
    libs = _libs()
    if not libs:
        return None
    try:
        found = _number(libs, SYSTEM, 'dOut' if kind == 'output' else 'dIn ')
        if not found:
            return None
        raw = _number(libs, found, 'tran')
        code = struct.pack('>I', raw).decode('latin-1') if raw is not None else None
        return {'id': found, 'name': _text(libs, found, 'lnam'), 'transport': TRANSPORTS.get(code, code)}
    except (OSError, ValueError, struct.error):
        return None


def recording():
    """The pids the microphone is running for now (any input device), or None when that cannot be read (before
    macOS 14.4, or off macOS)."""
    libs = _libs()
    if not libs:
        return None
    try:
        objects = _list(libs, SYSTEM, 'prs#')
        if objects is None:
            return None
        pids = set()
        for thing in objects:
            if _number(libs, thing, 'piri'):
                pid = _number(libs, thing, 'ppid')
                if pid:
                    pids.add(pid)
        return pids
    except (OSError, ValueError):
        return None


def speaking_here(pid=None, probe=None, parents=None):
    """Whether the microphone runs for this process or one above it (`pid`, by default this one's parent): the Claude Code
    that called Orbit is the one being spoken to. False also when it cannot be told (recording)."""
    pids = (probe or recording)()
    if not pids:
        return False
    if parents is None:
        try:
            listed = subprocess.run(['ps', '-axo', 'pid=,ppid='], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        parents = dict(tuple(int(part) for part in line.split()) for line in listed.splitlines() if len(line.split()) == 2)
    pid, seen = pid or os.getppid(), set()
    while pid and pid > 1 and pid not in seen:
        if pid in pids:
            return True
        seen.add(pid)
        pid = parents.get(pid)
    return False


def wireless(route):
    """Whether a device read by device() is a Bluetooth one."""
    return bool(route) and (route or {}).get('transport') in WIRELESS


def same(first, second):
    return bool(first and second) and first.get('id') == second.get('id')


def conversations():
    """Voice conversations going on now (Codex's /voice, the ChatGPT or Codex desktop app's): the Codex transcripts
    that hold one open (codex_voice.conversations). A queued reading waits while there is one (voice.py)."""
    from .codex_voice import conversations as going_on
    return going_on()
