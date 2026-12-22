#!/usr/bin/env python3
"""Model-free check of who holds the machine's memory (holders.py): added up, kept, told, and freed only by name.

Why (2026-12-22 14:28, macOS, 24 GB): the Mac stopped answering while the heavy-command gate worked. What was already
running (a dev server of 12 GB, a container VM, browsers, every session's MCP servers) was counted by nobody, nobody was
told, and nothing said afterwards who had held the memory.

  ① each process under its holder: the session it descends from, the automated browser, Docker, its application, its
    program; controls: a desktop application's own codex helper, a path that only appears in an argument
  ② sizes are the kernel's charge: a process whose pages are compressed is not read small; the live table agrees
  ③ kept: every round under pressure, every 5 minutes otherwise, a week; shown from before the restart
  ④ told once per shortage: critical, or warn under a fifth left; controls: warn with room, normal, the switch off
  ⑤ the list: leftovers, dev servers, containers, Docker; controls: a service launchd keeps, one's own tree, an MCP
    server whose session lives, no Docker, launchd not answering
  ⑥ stopping: only the IDs named, checked against the list of now; TERM only; a survivor is reported
  ⑦ dev servers at the gate: beside another one there must be room; alone it starts; a test beside one does not wait
    for it to end
  ⑧ the round and the command line

Nothing here stops a real process of yours, starts a model or touches the live Orbit home.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
os.environ['ORBIT_DESKTOP_NOTIFY'] = 'off'
for _name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_OFFLOAD', 'ORBIT_MACHINE', 'HARNESS_HOME', 'TMUX', 'TMUX_PANE',
              'CMUX_PANEL_ID', 'CMUX_SURFACE_ID', 'CMUX_WORKSPACE_ID', 'CLAUDECODE', 'CLAUDE_CODE_SESSION_ID',
              'CODEX_THREAD_ID'):
    os.environ.pop(_name, None)
CLI = [sys.executable, str(ROOT / 'bin' / 'cosmos-orbit')]

from harness import attach, holders, machine, patrol  # noqa: E402
from harness.store import Store  # noqa: E402
from verify_living_checklist import check, FAILED, make_repo  # noqa: E402

GB = 1024 ** 3
MB = 1024 ** 2
TOTAL = 24 * GB
SID = '0f0f0f0f-1111-4222-8333-444455556666'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
HELPER = ('/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework/Helpers/'
          'Google Chrome Helper (Renderer).app/Contents/MacOS/Google Chrome Helper (Renderer) --type=renderer')


def row(pid, ppid, size, args, started=None):
    return (pid, ppid, int(size), args, started)


def table():
    return [
        row(1, 0, 10 * MB, '/sbin/launchd'),
        row(100, 1, 300 * MB, '/Applications/cmux.app/Contents/MacOS/cmux'),
        row(110, 100, 2 * MB, '-zsh'),
        row(120, 110, 400 * MB, '/h/.local/bin/claude --session-id %s --settings x' % SID),
        row(121, 120, 200 * MB, 'node /h/.npm/_npx/9/node_modules/.bin/playwright-mcp'),
        row(122, 121, 100 * MB, CHROME + ' --headless --remote-debugging-pipe'),
        row(200, 1, 500 * MB, CHROME),
        row(201, 200, 1500 * MB, HELPER),
        row(300, 1, 200 * MB, CHROME + ' --headless=new --remote-debugging-port=9344'),
        row(301, 300, 700 * MB, HELPER),
        row(400, 1, 100 * MB, '/Applications/Docker.app/Contents/MacOS/com.docker.backend'),
        row(401, 1, 5 * GB, '/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/'
                            'com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine'),
        row(500, 1, 60 * MB, 'node node_modules/.bin/next dev --webpack --port 3144'),
        row(501, 500, 9 * GB, 'next-server (v16.2.7)'),
        row(600, 1, 150 * MB, 'node /h/.npm/_npx/9/node_modules/.bin/firebase mcp --only crashlytics'),
        row(700, 1, 80 * MB, '/h/.brain/python /h/brain/mcp-server.py'),
        row(800, 1, 90 * MB, '/Applications/ChatGPT.app/Contents/Resources/codex app-server'),
        row(900, 110, 3 * MB, '/bin/zsh -c ls /Applications/Foo.app/Contents/MacOS'),
    ]


class Runner:
    """What docker, launchctl, lsof and ps answer."""

    def __init__(self, docker=True, launchctl=True, listen=None, environ=None):
        self.docker, self.launchctl, self.environ, self.calls = docker, launchctl, environ or {}, []
        self.listen = {27117: 'com.docke', 6333: 'qdrant'} if listen is None else listen

    def __call__(self, argv, timeout=None):
        self.calls.append(list(argv))
        if argv[:2] == ['launchctl', 'list']:
            return (0, 'PID\tStatus\tLabel\n700\t0\tcom.brain\n-\t0\tcom.other\n') if self.launchctl else (1, '')
        if argv[0] == 'ps':
            return 0, ''.join('%s %s CLAUDE_CODE_SESSION_ID=%s\n' % (p, 'cmd', s) for p, s in self.environ.items())
        if argv[0] == 'lsof':
            return 0, ''.join('p1\nc%s\nn*:%d\n' % (program, port) for port, program in self.listen.items())
        if argv[:2] == ['docker', 'stats']:
            return (0, 'app-db\t339.6MiB / 7.6GiB\nold-store\t1.5GiB / 7.6GiB\n') if self.docker else (1, 'no daemon')
        if argv[:2] == ['docker', 'inspect']:
            return 0, json.dumps([
                {'Name': '/app-db', 'HostConfig': {'RestartPolicy': {'Name': 'no'}, 'PortBindings': {'27117/tcp': [{'HostPort': '27117'}]}}},
                {'Name': '/old-store', 'HostConfig': {'RestartPolicy': {'Name': 'always'}, 'PortBindings': {'6333/tcp': [{'HostPort': '6333'}]}}}])
        return 0, ''


def snap(available, pressure='normal', disk=100 * GB):
    return {'total': TOTAL, 'available': int(available), 'pressure': pressure, 'disk_free': disk, 'source': 'fixture'}


def held(rows):
    return {h['name']: h['bytes'] for h in holders.holders(rows)}


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-verify-holders-'))
    run(base)
    print('\n' + ('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS') + ' · ' + str(base))
    return 1 if FAILED else 0


def run(base):
    print('① each process under its holder')
    sizes = held(table())
    session = 'claude session 0f0f0f0f'
    check('a session holds everything it started: its MCP server and that one\'s browser',
          sizes.get(session) == 700 * MB, sizes)
    check("the user's browser with its pages, apart from the automated one", sizes.get('Google Chrome') == 2000 * MB
          and sizes.get('Automated browser') == 900 * MB, sizes)
    check('Docker with its virtual machine', sizes.get('Docker') == 5 * GB + 100 * MB, sizes)
    alone = held([r for r in table() if 'Docker.app' not in r[3]])
    check('…without Docker the machine is not called Docker (control)', 'Docker' not in alone
          and alone.get('Virtual machine') == 5 * GB, alone)
    check("a desktop application's own codex helper is the application, not a session (control)",
          sizes.get('ChatGPT') == 90 * MB and not any(n.startswith('codex') for n in sizes), sizes)
    check('a path in an argument names nobody (control)', 'Foo' not in sizes and sizes.get('zsh') == 5 * MB, sizes)
    check('nothing is lost or counted twice', sum(sizes.values()) == sum(r[2] for r in table()), sizes)

    print('② the kernel\'s charge')
    own = machine.footprints([os.getpid()])
    check('this process can be asked', own.get(os.getpid(), 0) > MB, own)
    check('…its peak is at least what it holds now', machine.footprints([os.getpid()], True).get(os.getpid(), 0)
          >= own.get(os.getpid(), 0) * 0.9, own)
    check('a process that does not exist is left out (control)', machine.footprints([99999999]) == {})
    listing = type('P', (), {'returncode': 0, 'stdout': '%d 1 58000 01:00 python service.py\n99999999 1 2000 01:00 other\n' % os.getpid()})
    with patch.object(machine.subprocess, 'run', return_value=listing), \
            patch.object(machine, 'footprints', return_value={os.getpid(): int(1.9 * GB)}):
        rows = machine.processes()
    check('a service ps shows at 58 MB resident is read at the 1.9 GB it is charged', rows[0][2] == int(1.9 * GB), rows)
    check('…one that cannot be asked keeps its resident size (control)', rows[1][2] == 2000 * 1024, rows)
    store = Store(base / 'learn')
    machine.learn(store, [{'kind': 'next dev', 'bytes': 9 * GB, 'pids': [1]}], peaks=lambda pids, peak: {1: int(12.2 * GB)})
    check('what a kind takes is the most it ever held, not what one look saw', machine.sizes(store)['next dev']['bytes']
          == int(12.2 * GB), machine.sizes(store))
    store.close()

    print('③ kept')
    store = Store(base / 'keep')
    now = time.time()
    some = holders.holders(table())
    wrote = [holders.keep(store, snap(14 * GB), some, now - 1000 + s) for s in (0, 60, 299, 300)]
    check('without pressure: every 5 minutes', wrote == [True, False, False, True], wrote)
    wrote = [holders.keep(store, snap(5 * GB, 'warn'), some, now - 600 + s) for s in (0, 60, 120)]
    check('…under pressure: every round', wrote == [True, True, True], wrote)
    shown = holders.before_restart(store, boot=now - 500)
    check('after a restart: the last records before it, newest first', len(shown) == 4 and shown[0]['pressure'] == 'warn'
          and shown[0]['holding'][0].startswith('next-server 9.0 GB') and shown[0]['at'] > shown[-1]['at'], shown)
    check('…nothing from after it, nothing when there is none (control)', holders.before_restart(store, boot=now - 5000) == [])
    holders.keep(store, snap(5 * GB, 'warn'), some, now + 8 * 86400)
    left = store.db.execute('SELECT COUNT(*) FROM machine_load').fetchone()[0]
    check('a week later the old ones are gone', left == 1, left)
    store.close()

    print('④ told once per shortage')
    store = Store(base / 'tell')
    sent = []

    def desktop(body):
        return ['notify', body]

    def notify(argv):
        sent.append(argv[1])
        return 0, ''

    def look(at, measured):
        return holders.look(store, table(), at, measured, notify, desktop)
    check('normal: nothing', look(now, snap(14 * GB)) is None and not sent, sent)
    check('warn with 10 GB left: nothing (a Mac reads warn through a working day)', look(now + 60, snap(10 * GB, 'warn')) is None
          and not sent, sent)
    look(now + 120, snap(4 * GB, 'warn'))
    check('warn under a fifth left: told, who holds it first and what to run', len(sent) == 1
          and sent[0].index('next-server 9.0 GB') < sent[0].index('Docker 5.1 GB') and 'cosmos-orbit machine free' in sent[0], sent)
    look(now + 180, snap(3 * GB, 'critical'))
    look(now + 700, snap(3 * GB, 'critical'))
    check('…the same shortage is not told again, however long it lasts', len(sent) == 1, sent)
    look(now + 1000, snap(14 * GB))
    look(now + 1400, snap(9 * GB, 'critical'))
    check('…over for ten minutes, then critical: told again', len(sent) == 2 and 'critical' in sent[1], sent)
    machine.configure(store.home, 'off')
    check("'machine off': nothing said, nothing kept (control)", look(now + 9000, snap(1 * GB, 'critical')) is None
          and len(sent) == 2, sent)
    machine.configure(store.home, 'on')
    check('nothing measured: nothing said (control)', holders.look(store, None, now, snap(1 * GB, 'critical'), notify, desktop) is None)
    store.close()

    print('⑤ what can be stopped')
    runner = Runner(environ={500: SID})
    found = {c['id']: c for c in holders.candidates(table(), runner, own=900)}
    check('an MCP server whose session is gone, an automated browser left alone, a dev server, containers, Docker',
          set(found) == {'p600', 'p300', 'p500', 'c:app-db', 'c:old-store', 'docker'}, sorted(found))
    check("…controls: launchd's own service, an MCP server and a browser under a live session are not",
          not {'p700', 'p121', 'p122'} & set(found), sorted(found))
    check('largest first, a tree counted whole', [c['id'] for c in holders.candidates(table(), runner, own=900)][0] == 'p500'
          and found['p500']['bytes'] == 9 * GB + 60 * MB, found['p500'])
    check('a detached dev server names the session that started it', '0f0f0f0f' in found['p500']['why'], found['p500'])
    check('a container whose port another program has is named so', 'qdrant' in found['c:old-store']['why']
          and 'restart=always' in found['c:old-store']['why'], found['c:old-store'])
    check('…one that is reached is not (control)', found['c:app-db']['why'] == 'a running container', found['c:app-db'])
    check('Docker says what only its own stop gives back', '1.8 GB' in found['docker']['why'], found['docker'])
    check('the caller\'s own tree is never listed', 'p500' not in {
        c['id'] for c in holders.candidates(table(), runner, own=501)})
    ids = {c['id'] for c in holders.candidates(table(), Runner(launchctl=False), own=900)}
    check('launchd does not answer: no leftover is guessed', not {'p600', 'p300', 'p700'} & ids, ids)
    quiet = Runner()
    ids = {c['id'] for c in holders.candidates([r for r in table() if 'Docker.app' not in r[3]], quiet, own=900)}
    check('Docker not running: never asked, so never started', 'docker' not in ids
          and not any(c[0] == 'docker' for c in quiet.calls), quiet.calls)
    store, root = Store(base / 'state'), make_repo(base, 'repo-state')
    attach.set_switch(store, 'on', root)
    task = attach.create(store, root, 'Look at the console', 'claude', SID, done=['D1 it renders'])
    why = {c['id']: c['why'] for c in holders.candidates(table(), runner, own=900, store=store)}['p500']
    check('…with its task, and that it may be in use while the session is open', task['id'] in why and 'may be using it' in why, why)
    store.end_session(SID)
    why = {c['id']: c['why'] for c in holders.candidates(table(), runner, own=900, store=store)}['p500']
    check('…ended: said so (control)', 'the session has ended' in why, why)

    print('⑥ stopping')
    asked = []

    def stopper(one, _table, _run):
        asked.append(one['id'])
        return {'id': one['id'], 'stopped': True}
    shown = holders.free(store, (), table(), runner, 900, stopper)
    check('without an ID: the list, nothing stopped', len(shown['can_be_stopped']) == 6 and not asked, (shown, asked))
    holders.free(store, ('p600',), table(), runner, 900, stopper)
    check('with one: only that one', asked == ['p600'], asked)
    for bad in (('p121',), ('p600', 'p424242')):
        try:
            holders.free(store, bad, table(), runner, 900, stopper)
            refused = False
        except ValueError:
            refused = True
        check('…%s, not in the list of now: refused, nothing stopped' % ' '.join(bad), refused and asked == ['p600'], asked)
    signals, runner = [], Runner()
    one = {c['id']: c for c in holders.candidates(table(), runner, own=900)}
    out = holders.stop(one['p500'], holders.Table(table()), runner, lambda pid, s: signals.append((pid, s)), lambda s: None,
                       lambda pid: False, 0)
    check('a process and its children get TERM, children first', out['stopped']
          and signals == [(501, signal.SIGTERM), (500, signal.SIGTERM)], (out, signals))
    out = holders.stop(one['p500'], holders.Table(table()), runner, lambda pid, s: signals.append((pid, s)), lambda s: None,
                       lambda pid: pid == 501, 0)
    check('…one that stays is reported, never killed', not out['stopped'] and '501' in out['detail']
          and {s for _, s in signals} == {signal.SIGTERM}, (out, signals))
    holders.stop(one['c:old-store'], holders.Table(table()), runner)
    holders.stop(one['docker'], holders.Table(table()), runner)
    acts = [c for c in runner.calls if c[:2] == ['docker', 'stop'] or c[:3] == ['docker', 'desktop', 'stop']]
    check('a container is stopped, not removed; Docker by its own command', acts == [['docker', 'stop', 'old-store'],
          ['docker', 'desktop', 'stop']], acts)
    real = subprocess.Popen(['sleep', '60'])
    out = holders.stop({'id': 'p%d' % real.pid, 'pid': real.pid}, holders.Table([row(real.pid, 1, MB, 'sleep 60')]),
                       alive=lambda pid: real.poll() is None)
    check('a real process of this test ends', out['stopped'] and real.poll() is not None, out)
    store.close()

    print('⑦ dev servers at the gate')
    kinds = {'npx next dev -p 3000': 'next dev', 'cd web && node node_modules/.bin/next dev --webpack': 'next dev',
             'npm run dev': 'npm|pnpm|yarn|bun dev', 'npx vite --port 5173': 'vite|webpack|nuxt|astro|expo dev server'}
    seen = {c: machine.kind_of(c) for c in kinds}
    check('a dev server is known by its command', seen == kinds, seen)
    light = ['rg "next dev" docs', 'npm run develop-docs', 'npx vite --version | cat', 'echo npm run dev']
    others = {c: machine.kind_of(c) for c in light[:2] + light[3:]}
    check('…controls: a search, another script, an echo are not', not any(others.values()), others)
    check('vite build stays a build, vitest a suite (controls)', machine.kind_of('npx vite build') == 'vite|webpack|turbo build'
          and machine.kind_of('npx vitest run') == 'vitest')
    store, root = Store(base / 'gate'), make_repo(base, 'repo-gate')
    attach.set_switch(store, 'on', root)
    running = [row(500, 1, 60 * MB, 'node node_modules/.bin/next dev --webpack', now - 600),
               row(501, 500, 9 * GB, 'next-server (v16.2.7)', now - 600)]

    def ask(command, call, available, rows, pressure='normal'):
        with patch.object(machine, 'footprints', return_value={}):
            return machine.gate(store.home, 'claude', {
                'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': command}, 'tool_use_id': call,
                'session_id': 'S-G', 'cwd': str(root)}, probe={'snapshot': snap(available, pressure), 'processes': rows})

    def reason(out):
        return ((out or {}).get('hookSpecificOutput') or {}).get('permissionDecisionReason') or ''
    out = ask('npx next dev -p 3001', 'g1', 10 * GB, running)
    check('a second dev server without room for what the first took: refused, and not told to wait for it to end',
          'no room' in reason(out) and 'already running' in reason(out) and 'sleep 60' not in reason(out), out)
    check('…with room it starts (control)', ask('npx next dev -p 3001', 'g2', 20 * GB, running) is None)
    store.db.execute('DELETE FROM machine_grants')
    store.db.commit()
    check('…the only one always starts', ask('npx next dev -p 3001', 'g3', 3 * GB, []) is None)
    store.db.execute('DELETE FROM machine_grants')
    store.db.commit()
    check('a test beside a dev server is alone: it does not wait for a server that never ends',
          ask('npx vitest run', 'g4', 3 * GB, running) is None)
    out = ask('npx vitest run', 'g5', 3 * GB, table(), 'critical')
    check('critical: the refusal names who holds the memory', 'Holding the memory: next-server 9.0 GB' in reason(out)
          and 'machine free' in reason(out), out)
    store.close()

    print('⑧ the round and the command line')
    log = io.StringIO()
    with patch.object(machine, 'processes', return_value=table()), patch.object(patrol, 'sweep', return_value=[]), \
            patch.object(machine, 'snapshot', return_value=snap(2 * GB, 'critical')), \
            patch.object(machine, 'footprints', return_value={}), contextlib.redirect_stderr(log):
        patrol.run_forever(base / 'round', sleep=lambda seconds: None, rounds=2)
    store = Store(base / 'round')
    kept = store.db.execute('SELECT COUNT(*) FROM machine_load').fetchone()[0]
    check('two rounds under critical pressure: both kept, told once', kept == 2 and log.getvalue().count('memory told') == 1,
          (kept, log.getvalue()))
    check('…and the dev server is learned', (machine.sizes(store).get('next dev') or {}).get('bytes') == 9 * GB + 60 * MB,
          machine.sizes(store))
    store.close()
    home = base / 'cli'
    Store(home).close()

    def cli(*args):
        done = subprocess.run(CLI + ['--home', str(home), 'machine'] + list(args), capture_output=True, text=True,
                              timeout=90, cwd=str(base))
        try:
            return json.loads(done.stdout)
        except ValueError:
            return {'error': (done.stderr or done.stdout)[-300:]}
    shown = cli()
    check('machine shows who holds the memory now and before the restart', shown.get('holding') and 'before_restart' in shown, shown)
    shown = cli('free', 'p99999999')
    check('machine free with an ID not in the list is refused', 'not in the list now' in shown.get('error', ''), shown)
    check('an ID without free is refused', 'error' in cli('on', 'p1'))
    guide = subprocess.run(CLI + ['commands'], capture_output=True, text=True, timeout=60).stdout
    check('the command reference names it', 'cosmos-orbit machine free' in guide)


if __name__ == '__main__':
    sys.exit(main())
