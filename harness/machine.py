"""The machine's room: a heavy command (a test suite, a type check, a build) waits while this machine has no room for
it, and Orbit does not wake an idle session while the kernel reports memory pressure or the disk is nearly full.

Why (2026-11-30 21:44, macOS, 24 GB of memory): three tasks went on at once under automatic supervision and five
subagents, each in its own worktree, ran `npm run typecheck` (tsc) and vitest again and again. The kernel's own record
(/Library/Logs/DiagnosticReports/JetsamEvent-*.ips) showed 43 node processes holding 21 GB and one tsc 4.4 GB; it killed
739 processes and the 15-minute load reached 78 on 12 cores. The disk was 97 % full, so the system could not page out
(Orbit's own store failed at 21:42 with "database or disk is full"). Every limit then was per session (subagents.py: at
most 5 at once) and each session kept it (3 and 2): nothing counted the machine. The same happened on 2026-11-23.

Measured at the call, with no number about one machine written down:
- memory the system can still give: macOS kern.memorystatus_level (the percentage the kernel's memory killer reads)
  of hw.memsize; Linux MemAvailable. Pressure: macOS kern.memorystatus_vm_pressure_level (1 normal, 2 warn, 4 critical).
- free disk on the volume of Orbit's home (on macOS the same APFS container holds the swap files).
- what a command of this kind took here: the largest size of a running one's process tree, sampled at every
  heavy call and on each patrol round, forgotten after KEEP_DAYS. A kind not yet measured counts UNMEASURED_SHARE of
  the memory. A process's size is what the kernel charges it, compressed pages included (footprints): the resident
  size ps reports leaves those out, so under pressure, when it matters, it reads low (measured 2026-12-22: a model
  service of 1.9 GB showed 58 MB).
- the heavy commands running now (one ps): each tree's size and start; and the places granted in the last
  RESERVE_SECONDS: a granted command seen running holds what it has not grown into yet, one not seen holds its whole
  size for START_SECONDS and then nothing (it ended: measured 2026-11-30, four one-second commands held 12 GB for two
  minutes and refused a fifth with nothing running).

The rule: refuse when the kernel reports critical pressure; otherwise one heavy command may always start when none other
runs or was just granted (waiting then would wait for nothing, and a full disk does not empty by waiting). Beside another
one, refuse when the free disk is below DISK_SHARE of the memory, or when what the system can give, less the reserved
places and FLOOR_SHARE of the memory (WARN_FLOOR_SHARE while the kernel reports pressure warn), is less than the kind's
size. Warn alone does not refuse (measured 2026-11-30 22:51-23:10: warn held for over 15 minutes at 44 % free with 2.8 GB
of swap, and refusing every heavy command then stopped every session's builds and tests). Nor does warn beside another
one any more: it was "one at a time" until 2026-12-10, when on a 48 GB Mac warn held for hours at 43-44 % free (20 GB)
and refused 309 of 663 heavy commands in two days (a Gradle build beside an xcodebuild of 0.1 GB), against 3 refused for
room; warn now keeps a fifth of the memory back instead (20 GB free
then leaves room for one 7.4 GB Gradle build beside what runs, not for two). Where nothing can be measured (another system, a failed
probe) nothing is refused.

A process is recognised by its command line as ps shows it: the shell line itself, or the program an interpreter runs
(`node …/node_modules/.bin/tsc` is tsc, `node …/vitest/vitest.mjs run` is vitest). A command run through
`cosmos-orbit offload run -- …` is the command it runs.

Switch: settings.json "machine": {"gate": "off"} (`cosmos-orbit machine off`), or one command run with the prefix
ORBIT_MACHINE=off. Claude Code and Codex alike: both report their shell calls to the PreToolUse hook as Bash.
"""
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

SETTING = 'machine'
ENV = 'ORBIT_MACHINE'
FLOOR_SHARE = 0.10         # memory left to the system and the apps the user is looking at
WARN_FLOOR_SHARE = 0.20    # the same while the kernel reports pressure warn: room is judged, more is kept back
DISK_SHARE = 0.5           # free disk below half the memory: paging out the memory has nowhere to go
UNMEASURED_SHARE = 0.125   # a kind never measured here is taken to need an eighth of the memory
RESERVE_SECONDS = 120      # a granted command's processes reach their size within this
START_SECONDS = 20         # a granted command not seen running after this has ended (or was never heavy): no place held
START_SLACK = 3            # ps reports start times to the second
KEEP_DAYS = 30             # a measured size older than this is measured again
KEEP_ROWS_DAYS = 7         # grants and refusals kept for `cosmos-orbit machine`
PS_TIMEOUT = 2
SHOWN = 5                  # running heavy commands named in a refusal
LINE_CHARS = 800
GB = 1024 ** 3
BYPASS = re.compile(r'(?:^|[\s;&|(])' + ENV + r'=(?:off|0|no|false)\b')
PRESSURE = {1: 'normal', 2: 'warn', 4: 'critical'}

# What is heavy: the suites offload.py already knows, then type checks and builds. A kind is the pattern's name.
_BUILDS = (
    ('npm|pnpm|yarn|bun typecheck', r'(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:typecheck|type-check|check-types|tsc)(?::\S+)?(?:\s|$)'),
    ('npm|pnpm|yarn|bun build', r'(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?build(?::\S+)?(?:\s|$)'),
    ('tsc', r'(?:tsc|vue-tsc)(?:\s|$)'),
    ('next build', r'next\s+build(?:\s|$)'),
    ('vite|webpack|turbo build', r'(?:vite|webpack|turbo|nx)\s+(?:run\s+\S+\s+)?build(?:\s|$)'),
    ('xcodebuild', r'xcodebuild(?:\s|$)'),
    ('swift build|test', r'swift\s+(?:build|test)(?:\s|$)'),
    ('gradle', r'gradlew?(?:\s|$)'),
    ('cargo build', r'cargo\s+(?:\+\S+\s+)?(?:build|check|clippy)(?:\s|$)'),
    ('go build', r'go\s+(?:build|vet)(?:\s|$)'),
    ('docker build|compose up', r'docker\s+(?:buildx\s+)?build(?:\s|$)|docker\s+compose\s+(?:\S+\s+)*?(?:build|up)(?:\s|$)'),
)
# Dev servers: heavy to start, then they stay. Nothing waits for one to end, so only another dev server counts them as
# running beside it; what they hold is already gone from the memory measured. Measured 2026-12-22 (macOS, 24 GB): one
# `next dev --webpack` reached 12.2 GB in 75 s: Next gives its server half the memory (next-dev.js, max-old-space-size)
# unless NODE_OPTIONS says otherwise.
_NODE = r'(?:(?:node|bun)\s+(?:-\S+\s+)*(?:\S*/)?)?'
_SERVERS = (
    ('next dev', _NODE + r'next\s+dev(?=\s|$)'),
    ('npm|pnpm|yarn|bun dev', r'(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?dev(?::\S+)?(?=\s|$)'),
    ('vite|webpack|nuxt|astro|expo dev server', _NODE + r'(?:vite(?:\s+dev|\s+serve)?(?=\s+-|\s*$)|webpack\s+serve|webpack-dev-server|'
     r'(?:nuxt|astro)\s+dev|expo\s+start)(?=\s|$)'),
)
STANDING = frozenset(name for name, _ in _SERVERS)
HEAP = 'NODE_OPTIONS=--max-old-space-size='
_COMPILED = None


def _patterns():
    from .offload import _CMD, SUITE_RES
    return SUITE_RES + tuple((name, re.compile(_CMD + pattern)) for name, pattern in _BUILDS + _SERVERS)


def kind_of(command):
    """The kind of heavy command a shell command line is, or None."""
    global _COMPILED
    if not command:
        return None
    if _COMPILED is None:
        _COMPILED = _patterns()
    text = command[:20000]
    for name, pattern in _COMPILED:
        if pattern.search(text):
            return name
    routed = _ROUTED.search(text)
    if routed:                                          # cosmos-orbit offload run -- ARGV | --shell 'PIPELINE'
        return kind_of(routed.group(1).strip().strip('\'"'))
    return None


# What ps shows of a process: a program an interpreter runs, by its path, maybe with an extension.
_ROUTED = re.compile(r'\boffload\s+run\b.*?(?:\s--\s+|\s--shell[=\s]+)(.+)$', re.S)
_INTERPRETER = re.compile(r'^(?:\S*/)?(?:node|nodejs|bun|deno|python[\d.]*|ruby)\s+(?:-\S+\s+)*(?=[^\s-])')
_NPM_EXEC = re.compile(r'^(?:\S*/)?npm\s+(?:exec|x)\s+(?:--\s+)?')
_SCRIPT_EXT = re.compile(r'^(\S+?)\.(?:js|mjs|cjs|ts)(?=\s|$)')


def process_kind(args):
    """The kind of heavy command a process is, from its command line as ps shows it, or None."""
    kind = kind_of(args)
    if kind or not args:
        return kind
    plain = _INTERPRETER.sub('', args.lstrip(), count=1)
    plain = _NPM_EXEC.sub('npx ', plain, count=1)
    plain = _SCRIPT_EXT.sub(r'\1', plain, count=1)
    return kind_of(plain) if plain != args.lstrip() else None


# ---------------------------------------------------------------- measuring

def _sysctl(*names):
    try:
        result = subprocess.run(['sysctl', '-n'] + list(names), capture_output=True, text=True, timeout=PS_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    values = result.stdout.split()
    if result.returncode or len(values) != len(names):
        return None
    try:
        return [int(v) for v in values]
    except ValueError:
        return None


def _meminfo():
    try:
        rows = Path('/proc/meminfo').read_text().splitlines()
    except OSError:
        return None
    values = {}
    for row in rows:
        parts = row.split()
        if len(parts) >= 2 and parts[1].isdigit():
            values[parts[0].rstrip(':')] = int(parts[1]) * 1024
    return values if 'MemTotal' in values and 'MemAvailable' in values else None


def snapshot(home):
    """{'total', 'available', 'pressure', 'disk_free', 'source'} (bytes), or None where nothing can be measured."""
    if sys.platform == 'darwin':
        values = _sysctl('hw.memsize', 'kern.memorystatus_level', 'kern.memorystatus_vm_pressure_level')
        if not values or not values[0] or not 0 <= values[1] <= 100:
            return None
        total, level, pressure = values
        result = {'total': total, 'available': total * level // 100, 'pressure': PRESSURE.get(pressure, 'unknown'),
                  'source': 'kern.memorystatus_level %d%%' % level}
    else:
        info = _meminfo()
        if not info:
            return None
        result = {'total': info['MemTotal'], 'available': info['MemAvailable'], 'pressure': 'normal',
                  'source': 'MemAvailable'}
    try:
        result['disk_free'] = shutil.disk_usage(str(home)).free
    except OSError:
        result['disk_free'] = None
    return result


def _elapsed(text):
    """Seconds from ps etime ([[dd-]hh:]mm:ss), or None."""
    days, _, clock = text.rpartition('-')
    parts = clock.split(':')
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts) or (days and not days.isdigit()):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds + int(days or 0) * 86400


class _Usage(ctypes.Structure):
    """struct rusage_info_v4 (<sys/resource.h>), read by proc_pid_rusage."""
    _fields_ = [('uuid', ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        'user', 'system', 'pkg_idle_wkups', 'interrupt_wkups', 'pageins', 'wired', 'resident', 'phys_footprint',
        'start', 'exit', 'child_user', 'child_system', 'child_pkg_idle_wkups', 'child_interrupt_wkups',
        'child_pageins', 'child_elapsed', 'diskio_read', 'diskio_written',
        'qos_default', 'qos_maintenance', 'qos_background', 'qos_utility', 'qos_legacy', 'qos_user_initiated',
        'qos_user_interactive', 'billed_system', 'serviced_system', 'logical_writes', 'lifetime_max_phys_footprint',
        'instructions', 'cycles', 'billed_energy', 'serviced_energy', 'interval_max_phys_footprint', 'runnable')]


def footprints(pids, peak=False):
    """{pid: bytes} the kernel charges to each process, compressed or swapped pages included; a process that cannot be
    asked (another user's) is left out. macOS: phys_footprint, what the kernel's memory killer counts. Linux: VmRSS
    and VmSwap. peak: the most each one ever held (Linux: VmHWM, resident only)."""
    sizes = {}
    if sys.platform == 'darwin':
        try:
            ask = ctypes.CDLL('/usr/lib/libproc.dylib').proc_pid_rusage
        except (OSError, AttributeError):
            return sizes
        for pid in pids:
            usage = _Usage()
            if ask(pid, 4, ctypes.byref(usage)) == 0:
                sizes[pid] = usage.lifetime_max_phys_footprint if peak else usage.phys_footprint
        return sizes
    for pid in pids:
        try:
            text = Path('/proc/%d/status' % pid).read_text()
        except (OSError, ValueError):
            continue
        found = re.findall(r'^Vm(?:%s):\s+(\d+) kB' % ('HWM' if peak else 'RSS|Swap'), text, re.M)
        if found:
            sizes[pid] = sum(map(int, found)) * 1024
    return sizes


def processes(now=None):
    """[(pid, ppid, bytes, command line, started)] of every process (bytes: footprints, or the resident size where that
    cannot be asked; started: epoch seconds), or None."""
    now = time.time() if now is None else now
    try:
        result = subprocess.run(['ps', '-axww', '-o', 'pid=,ppid=,rss=,etime=,args='], capture_output=True, text=True,
                                timeout=PS_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode:
        return None
    rows = []
    for line in result.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4 or not all(p.isdigit() for p in parts[:3]):
            continue
        elapsed = _elapsed(parts[3])
        rows.append((int(parts[0]), int(parts[1]), int(parts[2]) * 1024, parts[4] if len(parts) > 4 else '',
                     now - elapsed if elapsed is not None else None))
    sizes = footprints([row[0] for row in rows])
    return [row[:2] + (sizes.get(row[0], row[2]),) + row[3:] for row in rows]


def running(rows, own=None):
    """The heavy commands running now: [{'kind', 'pid', 'bytes', 'command'}], largest first. A process whose command
    line is a heavy kind and none of whose ancestors is one is a command; its size is its whole tree's."""
    own = os.getpid() if own is None else own
    parent = {row[0]: row[1] for row in rows}
    size = {row[0]: row[2] for row in rows}
    commands = {row[0]: row[3] for row in rows}
    started = {row[0]: row[4] for row in rows if len(row) > 4}
    kinds = {row[0]: process_kind(row[3]) for row in rows if row[0] != own}
    children = {}
    for row in rows:
        children.setdefault(row[1], []).append(row[0])

    def heavy_ancestor(pid):
        seen = set()
        pid = parent.get(pid)
        while pid and pid not in seen:
            seen.add(pid)
            if kinds.get(pid):
                return True
            pid = parent.get(pid)
        return False

    jobs = []
    for pid, kind in kinds.items():
        if not kind or heavy_ancestor(pid):
            continue
        total, stack, seen = 0, [pid], set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            total += size.get(current, 0)
            stack.extend(children.get(current, ()))
        jobs.append({'kind': kind, 'pid': pid, 'bytes': total, 'command': commands.get(pid, '')[:160],
                     'started': started.get(pid), 'pids': sorted(seen)})
    jobs.sort(key=lambda j: j['bytes'], reverse=True)
    return jobs


# ---------------------------------------------------------------- what was learned here

def _ensure(db):
    db.execute('CREATE TABLE IF NOT EXISTS machine_sizes (kind TEXT PRIMARY KEY, bytes INTEGER NOT NULL, '
               'at REAL NOT NULL, samples INTEGER NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS machine_grants (call TEXT PRIMARY KEY, kind TEXT, bytes INTEGER, '
               'at REAL NOT NULL, session TEXT, state TEXT NOT NULL, why TEXT)')


def learn(store, jobs, now=None, peaks=None):
    """Keep each kind's largest size seen within KEEP_DAYS: its tree now, or the most one process of it ever held (a
    look every minute misses a peak of seconds: a dev server read 9.0 GB, its kernel record 12.2)."""
    now = time.time() if now is None else now
    if not jobs:
        return
    biggest = {}
    for job in jobs:
        held = (peaks or footprints)(job.get('pids') or (), True)
        biggest[job['kind']] = max([biggest.get(job['kind'], 0), job['bytes']] + list(held.values()))
    with store.db:
        _ensure(store.db)
        for kind, size in biggest.items():
            row = store.db.execute('SELECT bytes, at, samples FROM machine_sizes WHERE kind=?', (kind,)).fetchone()
            if row and now - row['at'] <= KEEP_DAYS * 86400 and row['bytes'] >= size:
                store.db.execute('UPDATE machine_sizes SET samples=samples+1 WHERE kind=?', (kind,))
            else:
                store.db.execute('INSERT OR REPLACE INTO machine_sizes(kind, bytes, at, samples) VALUES(?,?,?,?)',
                                 (kind, size, now, (row['samples'] if row else 0) + 1))


def sizes(store):
    _ensure(store.db)
    return {row['kind']: dict(row) for row in store.db.execute('SELECT * FROM machine_sizes')}


def need(store, kind, total, now=None):
    """(bytes, 'measured' | 'unmeasured') a command of this kind is taken to need."""
    now = time.time() if now is None else now
    row = sizes(store).get(kind)
    if row and now - row['at'] <= KEEP_DAYS * 86400:
        return row['bytes'], 'measured'
    return int(total * UNMEASURED_SHARE), 'unmeasured'


def sample(store, probe=None, now=None):
    """One measurement for the patrol round: learn what runs. Returns the running heavy commands."""
    rows = probe.get('processes') if probe else processes(now)
    if rows is None:
        return []
    jobs = running(rows)
    learn(store, jobs, now)
    return jobs


# ---------------------------------------------------------------- the switch

def _settings(home):
    try:
        data = json.loads((Path(home) / 'settings.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    section = data.get(SETTING) if isinstance(data, dict) else None
    return section if isinstance(section, dict) else {}


def enabled(home):
    return str(_settings(home).get('gate', 'on')).lower() not in ('off', '0', 'false', 'no')


def configure(home, value):
    """`cosmos-orbit machine on|off`."""
    if value not in ('on', 'off'):
        raise ValueError('machine takes on or off: %r' % value)
    path = Path(home) / 'settings.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    section = data.get(SETTING) if isinstance(data.get(SETTING), dict) else {}
    if value == 'on':
        section.pop('gate', None)
    else:
        section['gate'] = 'off'
    if section:
        data[SETTING] = section
    else:
        data.pop(SETTING, None)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return value


# ---------------------------------------------------------------- deciding

def _gb(value):
    return '%.1f GB' % (value / GB) if value is not None else 'unknown'


def verdict(store, kind, measured, jobs, now=None, call=None, session=None):
    """(allowed, why, detail). Records the grant or the refusal; parallel calls decide one at a time."""
    now = time.time() if now is None else now
    total, available = measured['total'], measured['available']
    wanted, how = need(store, kind, total, now)
    warn = measured['pressure'] == 'warn'
    floor = int(total * (WARN_FLOOR_SHARE if warn else FLOOR_SHARE))
    disk_floor = int(total * DISK_SHARE)
    if store.db.in_transaction:
        store.db.commit()
    store.db.execute('BEGIN IMMEDIATE')                  # parallel hooks decide one at a time, each seeing the others
    try:
        _ensure(store.db)
        answered = store.db.execute('SELECT state, why FROM machine_grants WHERE call=?', (call,)).fetchone() \
            if call else None
        if answered:
            store.db.commit()
            return answered['state'] == 'granted', answered['why'], None   # this call was answered already
        grants = store.db.execute("SELECT kind, bytes, at FROM machine_grants WHERE state='granted' AND at>=? "
                                  "ORDER BY at", (now - RESERVE_SECONDS,)).fetchall()
        reserved = held(grants, jobs, now)
        beside = [j for j in jobs if j['kind'] not in STANDING or kind in STANDING]   # what this one would run beside
        alone = not beside and not reserved
        room = available - reserved - floor
        why = None
        if measured['pressure'] == 'critical':
            why = 'the kernel reports memory pressure (critical)'
        elif alone:
            why = None                                   # the only one: waiting would wait for nothing
        elif measured.get('disk_free') is not None and measured['disk_free'] < disk_floor:
            why = 'the disk has %s free, under half the memory (%s), so the system cannot page out' % (
                _gb(measured['disk_free']), _gb(disk_floor))
        elif room < wanted:
            why = 'no room: %s free, %s held for commands just started, %s kept for the system%s; a %s took %s here' % (
                _gb(available), _gb(reserved), _gb(floor),
                ' (a fifth: the kernel reports memory pressure warn)' if warn else '', kind,
                _gb(wanted) + ('' if how == 'measured' else ' (not measured yet: an eighth of the memory)'))
        allowed = why is None
        store.db.execute('INSERT OR REPLACE INTO machine_grants(call, kind, bytes, at, session, state, why) '
                         'VALUES(?,?,?,?,?,?,?)', (call or 'probe:%f' % now, kind, wanted, now, session,
                                                   'granted' if allowed else 'refused', why))
        store.db.execute('DELETE FROM machine_grants WHERE at<?', (now - KEEP_ROWS_DAYS * 86400,))
        store.db.commit()
    except BaseException:
        store.db.rollback()
        raise
    jobs = beside
    detail = {'kind': kind, 'need': wanted, 'need_from': how, 'available': available, 'reserved': reserved,
              'floor': floor, 'pressure': measured['pressure'], 'disk_free': measured.get('disk_free'),
              'running': [{k: j[k] for k in ('kind', 'pid', 'bytes')} for j in jobs[:SHOWN]], 'alone': alone}
    return allowed, why, detail


def held(grants, jobs, now):
    """The memory the commands granted in the last RESERVE_SECONDS still hold beyond what they show now. A grant whose
    command runs (a running one of its kind that started after it) holds what it has not grown into yet; one not seen
    yet holds all of it for START_SECONDS, then nothing (it ended, or never was heavy: `pytest --version`)."""
    claimed, total = set(), 0
    for grant in grants:
        match = next((j for j in jobs if j['kind'] == grant['kind'] and j['pid'] not in claimed
                      and j.get('started') is not None and j['started'] >= grant['at'] - START_SLACK), None)
        if match:
            claimed.add(match['pid'])
            total += max(0, (grant['bytes'] or 0) - match['bytes'])
        elif now - grant['at'] < START_SECONDS:
            total += grant['bytes'] or 0
    return total


def refusal_text(kind, why, jobs, holding=None):
    """The refusal the session reads. A dev server beside another does not end by waiting: use that one, or a smaller heap. The way round it is the user's to choose, not the session's: a session that
    prefixed it by itself would bring back the very night this guards against."""
    if kind not in STANDING:
        jobs = [j for j in jobs if j['kind'] not in STANDING]
    names = ', '.join('%s pid %d %s' % (j['kind'], j['pid'], _gb(j['bytes'])) for j in jobs[:SHOWN])
    more = ' and %d more' % (len(jobs) - SHOWN) if len(jobs) > SHOWN else ''
    text = ('Orbit: not started — this machine has no room for another %s now: %s. %s'
            '%s Only if the user tells you to run it anyway, prefix %s=off.' % (
                kind, why, (('Running: %s%s. ' % (names, more)) if names else '')
                + (('Holding the memory: %s; the user can free some: cosmos-orbit machine free. ' % holding) if holding else ''),
                'Use the dev server already running, stop one you started, or start this one with a smaller heap.'
                if kind in STANDING and jobs else
                'Wait for one to finish (for example `sleep 60`, then run it again) or do other work meanwhile.', ENV))
    return text[:LINE_CHARS]


def _holding(rows, measured):
    """Who holds the memory, for a refusal under critical pressure: then waiting for a command is not what helps."""
    if measured['pressure'] != 'critical' or not rows:
        return None
    from . import holders
    return holders.line(holders.holders(rows))


def gate(home, host, payload, environ=None, probe=None, now=None):
    """The PreToolUse answer for a shell call, or None. Silent unless the command is heavy and the machine is short."""
    env = os.environ if environ is None else environ
    if not isinstance(payload, dict) or payload.get('tool_name') != 'Bash':
        return None
    from .offload import _command
    command = _command(payload)
    kind = kind_of(command)
    if not kind:
        return None
    if BYPASS.search(command[:20000]) or str(env.get(ENV, '')).lower() in ('off', '0', 'no', 'false'):
        return None
    home = Path(home)
    if not (home / 'tasks.sqlite3').is_file() or not enabled(home):
        return None
    measured = probe.get('snapshot') if probe else snapshot(home)
    if not measured:
        return None                                       # nothing measured: never refuse on a guess
    rows = probe.get('processes') if probe else processes(now)
    jobs = running(rows) if rows is not None else []
    from .store import Store
    store = Store(home)
    try:
        from .attach import hook_root
        session = payload.get('session_id')
        if hook_root(store, payload.get('cwd') or os.getcwd(), session, 'pre-tool') is None:
            return None                                   # Orbit is off for this session
        learn(store, jobs, now)
        allowed, why, detail = verdict(store, kind, measured, jobs, now, payload.get('tool_use_id'), session)
        if allowed:
            return None
        try:
            if detail is None:
                raise LookupError('answered before: recorded then')
            from .offload import record, session_task
            record(store, session_task(store, session) if session else None, 'machine_refused',
                   dict(detail, why=why, session=session, command=(command or '')[:200],
                        by_subagent=payload.get('agent_id')))
        except Exception:  # noqa: BLE001 - the record is never worth the answer
            pass
        return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                       'permissionDecisionReason': refusal_text(kind, why, jobs, _holding(rows, measured))}}
    finally:
        store.close()


def wake_blocked(home, probe=None, environ=None):
    """True when not even one line may be typed into an idle session: critical memory pressure or a nearly full disk.
    'warn' only holds back heavy commands (the PreToolUse guard refuses those whatever woke the session). Measured
    2026-12-07: this Mac read 'warn' through the working day (466 heavy commands refused in seven days), and the patrol,
    which stood down on 'warn' (tight), continued no session at all in those seven days."""
    env = os.environ if environ is None else environ
    if not enabled(home) or str(env.get(ENV, '')).lower() in ('off', '0', 'no', 'false'):
        return False
    measured = probe.get('snapshot') if probe else snapshot(home)
    if not measured:
        return False
    if measured['pressure'] == 'critical':
        return True
    disk = measured.get('disk_free')
    return disk is not None and disk < measured['total'] * DISK_SHARE


def tight(home, probe=None, environ=None):
    """True when Orbit should not wake an idle session: the kernel reports pressure or the disk is nearly full.
    Unknown is not tight; ORBIT_MACHINE=off in this process's environment (a test) is not tight."""
    env = os.environ if environ is None else environ
    if not enabled(home) or str(env.get(ENV, '')).lower() in ('off', '0', 'no', 'false'):
        return False
    measured = probe.get('snapshot') if probe else snapshot(home)
    if not measured:
        return False
    if measured['pressure'] in ('warn', 'critical'):
        return True
    disk = measured.get('disk_free')
    return disk is not None and disk < measured['total'] * DISK_SHARE


# ---------------------------------------------------------------- showing

def view(store, probe=None, now=None):
    """`cosmos-orbit machine`: what is measured now, what each kind took here, what runs, recent grants and refusals."""
    now = time.time() if now is None else now
    measured = probe.get('snapshot') if probe else snapshot(store.home)
    rows = probe.get('processes') if probe else processes()
    jobs = running(rows) if rows is not None else []
    if jobs:
        learn(store, jobs, now)
    _ensure(store.db)
    recent = [dict(r) for r in store.db.execute('SELECT * FROM machine_grants ORDER BY at DESC LIMIT 20')]

    from . import holders
    held = holders.holders(rows, holders._named(store)) if rows else []

    def shown(value):
        return _gb(value) if isinstance(value, int) and not isinstance(value, bool) else value

    return {
        'gate': 'on' if enabled(store.home) else 'off',
        'measured': {k: shown(v) for k, v in measured.items()} if measured else None,
        'floor': _gb(int(measured['total'] * FLOOR_SHARE)) if measured else None,
        'disk_floor': _gb(int(measured['total'] * DISK_SHARE)) if measured else None,
        'holding': ['%s %s' % (h['name'], _gb(h['bytes'])) for h in held[:holders.KEPT]],
        'before_restart': holders.before_restart(store),
        'wakes_sessions': (not tight(store.home, {'snapshot': measured})) if measured else None,
        'running': [dict({k: v for k, v in j.items() if k != 'pids'}, bytes=_gb(j['bytes']), started=time.strftime('%m-%d %H:%M:%S', time.localtime(j['started']))
                         if j.get('started') else None) for j in jobs],
        'sizes': {k: {'bytes': _gb(v['bytes']), 'samples': v['samples'],
                      'measured': time.strftime('%Y-%m-%d %H:%M', time.localtime(v['at']))}
                  for k, v in sorted(sizes(store).items())},
        'recent': [{'at': time.strftime('%m-%d %H:%M:%S', time.localtime(r['at'])), 'kind': r['kind'],
                    'state': r['state'], 'need': _gb(r['bytes']), 'why': r['why'], 'session': r['session']}
                   for r in recent],
    }
