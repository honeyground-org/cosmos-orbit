"""Who holds this machine's memory: kept every round, told before the machine stops answering, freed when the user picks.

Why (2026-12-22 14:28, macOS, 24 GB): the Mac stopped answering and was restarted. machine.py had done its part: it
refused heavy commands at 14:21, 14:22 (the kernel reported critical pressure) and 14:24. But it looks only when a heavy
command starts. What was already there was counted by nobody: a container VM, two browsers, every session with its MCP
servers, dev servers. Nobody was told, nothing offered to give memory back, and after the restart no record said who had
held it. The kernel's own record of the crash before (JetsamEvent, 2026-12-15) did: browsers 17.9 GB, node 13.0 GB (one
process 11.7 GB), Docker 11.8 GB on a 24 GB machine.

Three things, all measured at the time, with no number about one machine written down:
- Kept: each round of the patrol adds up every process under its holder and keeps the largest (every round under
  pressure, every CALM_EVERY seconds otherwise, for KEEP_DAYS). After a restart `cosmos-orbit machine` shows the last
  ones before it.
- Told: when the kernel reports critical pressure, or warn with less than a fifth of the memory left, the user is told
  once who holds it and what to run; again only after CALM_AFTER seconds without it.
- Freed: `cosmos-orbit machine free` lists what can be stopped, with its size and why; `machine free ID …` stops the
  ones named (TERM, or the container's own stop) and says what is still running. Orbit never stops anything by itself:
  a container or a dev server no one seems to use may be another session's.

A holder is, for each process: the coding session it descends from, else the automated browser it descends from, else
its application, else its program. Sizes are the memory the kernel charges to the process, compressed pages included
(machine.footprints).
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

from . import machine

CALM_EVERY = 300           # seconds between two records while there is no pressure
CALM_AFTER = 600           # this long without shortage ends it: the next one is told again
KEEP_DAYS = 7
KEPT = 8                   # holders kept per record
TOLD = 3                   # holders named in the notice
BEFORE = 5                 # records shown from before a restart
DOCKER_TIMEOUT = 15
STOP_WAIT = 10             # seconds a stopped process gets to leave
KEY = 'machine:shortage'

_SESSION = re.compile(r'^(?:\S*/)?(claude|codex)(?=\s|$)')
_SESSION_ID = re.compile(r'(?:--session-id|--resume|\sresume)[\s=]+([0-9a-f]{8}-[0-9a-f-]{27})')
_APP = re.compile(r'^(/.*?/([^/]+)\.app)/Contents/')
_XPC = re.compile(r'/([^/]+)\.xpc/')
_AUTOMATED = re.compile(r'\s--headless\b|\s--remote-debugging-(?:port|pipe)\b|/ms-playwright/|chrome-headless-shell')
_VM = 'com.apple.Virtualization.VirtualMachine'
_MCP = re.compile(r'(?<![A-Za-z])mcp(?![A-Za-z])')
_UNITS = {'B': 1, 'KIB': 1024, 'MIB': 1024 ** 2, 'GIB': 1024 ** 3, 'KB': 1000, 'MB': 1000 ** 2, 'GB': 1000 ** 3}


# ---------------------------------------------------------------- who holds it

def _plain(args):
    """The program an interpreter runs, as machine.process_kind reads it."""
    text = machine._INTERPRETER.sub('', (args or '').lstrip(), count=1)
    return machine._SCRIPT_EXT.sub(r'\1', text, count=1)


def _application(args):
    found = _APP.match(args or '')
    if not found or ' /' in found.group(1) or ' -' in found.group(1) or found.group(2) == 'Python':
        return None                                      # a path in an argument, or an interpreter shipped as an app
    return found.group(2)


def session_of(args):
    """'claude' | 'codex' when this command line is a coding session (not a desktop application's helper)."""
    if _application(args):
        return None
    found = _SESSION.match(_plain(args))
    return found.group(1) if found else None


def _own_name(args, docker):
    if _VM in args:
        return 'Docker' if docker else 'Virtual machine'
    app = _application(args)
    if app:
        return app
    xpc = _XPC.search(args.split(' --')[0])
    if xpc:
        return xpc.group(1)
    return os.path.basename((_plain(args).split() or ['?'])[0]).lstrip('-') or '?'


class Table:
    """One process table: parents, children, and the holder of each process."""

    def __init__(self, rows):
        self.rows = {row[0]: row for row in rows}
        self.children = {}
        for row in rows:
            self.children.setdefault(row[1], []).append(row[0])
        self.docker = any('/Docker.app/' in row[3] for row in rows)

    def args(self, pid):
        return self.rows[pid][3] or ''

    def line(self, pid):
        """This process and its ancestors, nearest first."""
        seen = []
        while pid in self.rows and pid not in seen:
            seen.append(pid)
            pid = self.rows[pid][1]
        return seen

    def tree(self, pid):
        out, stack = [], [pid]
        while stack:
            current = stack.pop()
            if current not in out:
                out.append(current)
                stack.extend(self.children.get(current, ()))
        return out

    def size(self, pid):
        return sum(self.rows[p][2] for p in self.tree(pid) if p in self.rows)

    def session(self, pid):
        """The outermost coding session this process belongs to, or None."""
        found = [p for p in self.line(pid) if session_of(self.args(p))]
        return found[-1] if found else None

    def automated(self, pid):
        found = [p for p in self.line(pid) if _AUTOMATED.search(self.args(p)) and ' --type=' not in self.args(p)]
        return found[-1] if found else None


def holders(rows, name=None):
    """[{'name', 'bytes', 'processes'}], largest first. name(kind, session id) names a session."""
    table, total = Table(rows), {}
    for pid, row in table.rows.items():
        root = table.session(pid)
        if root is not None:
            args = table.args(root)
            found = _SESSION_ID.search(args)
            label = (name or _session_name)(session_of(args), found.group(1) if found else None)
            key = ('session', root)
        elif table.automated(pid) is not None:
            key = label = 'Automated browser'
        else:
            key = label = _own_name(row[3] or '', table.docker)
        held = total.setdefault(key, {'name': label, 'bytes': 0, 'processes': 0})
        held['bytes'] += row[2]
        held['processes'] += 1
    return sorted(total.values(), key=lambda h: h['bytes'], reverse=True)


def _session_name(kind, session):
    return '%s session%s' % (kind, ' ' + session[:8] if session else '')


def _named(store):
    def name(kind, session):
        bound = store.session_task(session) if session else None
        return _session_name(kind, session) + (' (task %s)' % bound['task_id'] if bound else '')
    return name


def _state(store, session):
    """What the ledger knows about the session that started something: is it still open, and on which task."""
    bound = store.session_task(session) if store else None
    if not bound:
        return ''
    return ' (task %s, %s)' % (bound['task_id'], 'the session has ended' if bound['ended'] else 'the session is open: it may be using it')


def line(held, count=TOLD):
    return ' · '.join('%s %s' % (h['name'], machine._gb(h['bytes'])) for h in held[:count])


# ---------------------------------------------------------------- kept and told

def _ensure(db):
    db.execute('CREATE TABLE IF NOT EXISTS machine_load (at REAL PRIMARY KEY, pressure TEXT, available INTEGER, '
               'holders TEXT NOT NULL)')


def short(measured):
    """The machine is about to stop answering: critical, or warn with less than the share the gate keeps back."""
    return measured['pressure'] == 'critical' or (
        measured['pressure'] == 'warn' and measured['available'] < measured['total'] * machine.WARN_FLOOR_SHARE)


def keep(store, measured, held, now=None):
    """Record who holds the memory; True when this round wrote one."""
    now = time.time() if now is None else now
    with store.db:
        _ensure(store.db)
        last = store.db.execute('SELECT MAX(at) FROM machine_load').fetchone()[0]
        if measured['pressure'] == 'normal' and last is not None and 0 <= now - last < CALM_EVERY:
            return False
        store.db.execute('INSERT OR REPLACE INTO machine_load(at, pressure, available, holders) VALUES(?,?,?,?)',
                         (now, measured['pressure'], measured['available'], json.dumps(held[:KEPT], ensure_ascii=False)))
        store.db.execute('DELETE FROM machine_load WHERE at<?', (now - KEEP_DAYS * 86400,))
    return True


def tell(store, measured, held, now=None, runner=None, desktop=None):
    """Tell the user once per shortage. Returns the text sent, or None."""
    from . import attention, wake
    now = time.time() if now is None else now
    try:
        last = float(store.preference(KEY) or 0)         # when a shortage was last seen
    except ValueError:
        last = 0
    if not short(measured):
        return None
    store.preference(KEY, repr(now))
    if 0 <= now - last < CALM_AFTER:
        return None                                      # the same shortage goes on
    body = 'Orbit: this machine is running out of memory (%s, %s left). Holding it: %s. To free some: cosmos-orbit machine free' % (
        measured['pressure'], machine._gb(measured['available']), line(held))
    argv = (attention.desktop_command if desktop is None else desktop)(body)
    if argv:
        (runner or wake._run)(argv)
    return body


def look(store, rows, now=None, probe=None, runner=None, desktop=None):
    """The round's part: record, and tell when it is short. Nothing measured, nothing said."""
    if not machine.enabled(store.home):
        return None
    measured = probe if probe is not None else machine.snapshot(store.home)
    if not measured or not rows:
        return None
    held = holders(rows, _named(store))
    keep(store, measured, held, now)
    return tell(store, measured, held, now, runner, desktop)


def _record(row):
    return {'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(row['at'])), 'pressure': row['pressure'],
            'available': machine._gb(row['available']),
            'holding': ['%s %s' % (h['name'], machine._gb(h['bytes'])) for h in json.loads(row['holders'])]}


def before_restart(store, boot=None):
    """The last records before this boot, newest first ([] when there are none)."""
    from .restore import boot_time
    boot = boot_time() if boot is None else boot
    if not boot:
        return []
    _ensure(store.db)
    return [_record(row) for row in store.db.execute(
        'SELECT * FROM machine_load WHERE at<? ORDER BY at DESC LIMIT ?', (boot, BEFORE))]


# ---------------------------------------------------------------- what can be freed

def _run(argv, timeout=DOCKER_TIMEOUT):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        return 1, str(error)
    return done.returncode, done.stdout if done.returncode == 0 else (done.stderr or done.stdout)


def _bytes(text):
    found = re.match(r'\s*([\d.]+)\s*([A-Za-z]+)', text or '')
    return int(float(found.group(1)) * _UNITS.get(found.group(2).upper(), 0)) if found else None


def _listeners(run):
    """{port: {program names listening on it}}, or None where it cannot be asked."""
    code, out = run(['lsof', '-nP', '-iTCP', '-sTCP:LISTEN', '-Fcn'])
    if code:
        return None
    ports, program = {}, ''
    for entry in out.splitlines():
        if entry[:1] == 'c':
            program = entry[1:]
        elif entry[:1] == 'n' and entry.rpartition(':')[2].isdigit():
            ports.setdefault(int(entry.rpartition(':')[2]), set()).add(program)
    return ports


def containers(run):
    """The running containers: [{'name', 'bytes', 'why', 'restart'}]; [] when Docker does not answer."""
    code, out = run(['docker', 'stats', '--no-stream', '--format', '{{.Name}}\t{{.MemUsage}}'])
    if code:
        return []
    sizes = {name: _bytes(usage) for name, _, usage in (row.partition('\t') for row in out.splitlines()) if name}
    if not sizes:
        return []
    code, out = run(['docker', 'inspect'] + sorted(sizes))
    try:
        details = {d['Name'].lstrip('/'): d.get('HostConfig') or {} for d in json.loads(out)} if code == 0 else {}
    except (ValueError, KeyError, TypeError):
        details = {}
    listening = _listeners(run)
    rows = []
    for name, size in sizes.items():
        host = details.get(name) or {}
        restart = (host.get('RestartPolicy') or {}).get('Name') or 'no'
        wanted = {int(b['HostPort']) for bound in (host.get('PortBindings') or {}).values() for b in bound or ()
                  if str(b.get('HostPort') or '').isdigit()}
        taken = sorted(p for p in wanted if listening and listening.get(p)
                       and not any('docke' in program.lower() for program in listening[p]))
        why = 'a running container'
        if taken:
            why = 'its port %s belongs to %s: nothing on this machine reaches this container' % (
                ', '.join(map(str, taken)), ', '.join(sorted({n for p in taken for n in listening[p]})))
        rows.append({'name': name, 'bytes': size or 0, 'why': why, 'restart': restart, 'taken': bool(taken)})
    return sorted(rows, key=lambda r: r['bytes'], reverse=True)


def managed(run):
    """The processes launchd itself keeps running, or None where that cannot be asked."""
    if sys.platform != 'darwin':
        return None
    code, out = run(['launchctl', 'list'])
    if code:
        return None
    return {int(row.split()[0]) for row in out.splitlines() if row.split() and row.split()[0].isdigit()}


def starters(pids, run):
    """{pid: session ID} from the environment a coding session gives what it starts. A process that left its session
    (nohup, its shell ended) still carries it; one that hides its environment is left out."""
    if not pids:
        return {}
    from .restore import SESSION_ENV
    found = {}
    if sys.platform == 'darwin':
        code, out = run(['ps', '-Eww', '-o', 'pid=,command=', '-p', ','.join(map(str, pids))])
        texts = [row.strip().partition(' ')[::2] for row in out.splitlines()] if code == 0 else []
    else:
        texts = []
        for pid in pids:
            try:
                with open('/proc/%d/environ' % pid, 'rb') as handle:
                    texts.append((str(pid), handle.read().replace(b'\0', b' ').decode('utf-8', 'replace')))
            except OSError:
                continue
    for pid, text in texts:
        carried = SESSION_ENV.search(text)
        if carried and pid.isdigit():
            found[int(pid)] = carried.group(1)
    return found


def candidates(rows, run=_run, own=None, store=None):
    """What can be stopped to give memory back, largest first: [{'id', 'bytes', 'what', 'why', ...}]."""
    table = Table(rows)
    mine = set(table.line(os.getpid() if own is None else own))
    services = managed(run)
    found, taken = [], set()

    def add(pid, what, why):
        if pid in mine or pid in taken:
            return
        taken.update(table.tree(pid))
        found.append({'id': 'p%d' % pid, 'bytes': table.size(pid), 'what': what, 'why': why, 'pid': pid,
                      'command': table.args(pid)[:160]})

    for pid, row in table.rows.items():                  # its parent is gone and no service manager keeps it
        if row[1] != 1 or services is None or pid in services or _application(row[3]) == 'Docker':
            continue
        if _MCP.search(row[3] or '') and not _application(row[3]):
            add(pid, 'MCP server', 'the session that started it is gone: nothing can talk to it any more')
        elif table.automated(pid) == pid:
            add(pid, 'automated browser', 'the command that started it has ended; a script may still be driving it')
    for job in machine.running(rows):                    # heavy commands and dev servers; only the ones that stay
        if job['kind'] in machine.STANDING:
            add(job['pid'], 'dev server', 'not started by a session Orbit can name')
    started = starters([c['pid'] for c in found], run)
    for one in found:
        session = next((started[p] for p in table.tree(one['pid']) if p in started), None)
        if session and one['what'] != 'MCP server':
            one['why'] = 'started by session %s%s' % (session[:8], _state(store, session))
    if table.docker:
        inside = containers(run)
        for one in inside:
            found.append({'id': 'c:' + one['name'], 'bytes': one['bytes'], 'what': 'container', 'container': one['name'],
                          'why': one['why'] + ('; starts again with Docker (restart=%s)' % one['restart']
                                               if one['restart'] != 'no' else '')})
        whole = sum(row[2] for row in table.rows.values() if _own_name(row[3] or '', True) == 'Docker')
        found.append({'id': 'docker', 'bytes': whole, 'what': 'Docker itself',
                      'why': 'its containers use %s; the rest comes back only when Docker stops' % machine._gb(
                          sum(one['bytes'] for one in inside))})
    return sorted(found, key=lambda c: c['bytes'], reverse=True)


def _gone(table, pids, wait, sleep, alive):
    left = list(pids)
    until = time.time() + wait
    while True:
        left = [pid for pid in left if alive(pid)]
        if not left or time.time() >= until:
            return left
        sleep(0.2)


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop(one, table, run=_run, kill=os.kill, sleep=time.sleep, alive=_alive, wait=STOP_WAIT):
    """Stop one candidate. Returns {'id', 'stopped', 'detail'}; nothing is ever killed outright."""
    if one['id'] == 'docker':
        code, out = run(['docker', 'desktop', 'stop'], 120)
        return {'id': one['id'], 'stopped': code == 0, 'detail': 'docker desktop start brings it back' if code == 0 else out.strip()[:200]}
    if one.get('container'):
        code, out = run(['docker', 'stop', one['container']], 60)
        return {'id': one['id'], 'stopped': code == 0,
                'detail': 'docker start %s brings it back; its data is kept' % one['container'] if code == 0 else out.strip()[:200]}
    pids = table.tree(one['pid'])
    for pid in reversed(pids):
        try:
            kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            return {'id': one['id'], 'stopped': False, 'detail': 'not permitted'}
    left = _gone(table, pids, wait, sleep, alive)
    return {'id': one['id'], 'stopped': not left,
            'detail': 'still running after %d s: %s' % (wait, ', '.join(map(str, left))) if left else 'ended'}


def free(store, ids=(), rows=None, run=_run, own=None, stopper=stop):
    """`cosmos-orbit machine free [ID …]`: the list, or stop the ones named. The list is made again at the call, so an
    ID whose process ended, or whose number another program took, is refused rather than stopped."""
    rows = machine.processes() if rows is None else rows
    if not rows:
        raise ValueError('the processes of this machine cannot be read')
    listed = candidates(rows, run, own, store)
    shown = [{'id': c['id'], 'holds': machine._gb(c['bytes']), 'what': c['what'], 'why': c['why'],
              **({'command': c['command']} if c.get('command') else {})} for c in listed]
    if not ids:
        return {'holding': ['%s %s' % (h['name'], machine._gb(h['bytes'])) for h in holders(rows, _named(store))[:KEPT]],
                'can_be_stopped': shown,
                'next': 'cosmos-orbit machine free ID [ID …] stops the ones named. Nothing is stopped without its ID.'}
    known = {c['id']: c for c in listed}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise ValueError('not in the list now: %s (cosmos-orbit machine free shows it)' % ', '.join(unknown))
    table = Table(rows)
    return {'stopped': [stopper(known[i], table, run) for i in dict.fromkeys(ids)]}
