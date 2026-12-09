#!/usr/bin/env python3
"""Model-free check of the machine's room (machine.py): a heavy command waits while this machine has no room for it,
and Orbit wakes no idle session while the kernel reports memory pressure or the disk is nearly full.

Why (2026-11-30 21:44, macOS, 24 GB): three tasks under automatic supervision and five subagents, each in its own
worktree, ran tsc and vitest again and again; the kernel's record showed 43 node processes holding 21 GB and one tsc
4.4 GB, and it killed 739 processes. Every limit was per session; nothing counted the machine.

The machine is replaced by fixtures (a snapshot and a process table), so every rule is checked with a control:

  ① what is heavy: type checks, builds, suites, a command run through offload; a process by what ps shows of it
    (an interpreter running .../tsc); controls: rg, echo, git, an editor's tsserver, an MCP server
  ② critical kernel memory pressure refuses even alone; warn keeps a fifth of the memory back beside another one
  ③ one alone always starts without pressure: with little memory free, with the disk nearly full
  ④ beside a running one: refused when the room left is less than what that kind took here (learned from the running
    process tree), allowed when it fits; refused when the disk is under half the memory
  ⑤ six parallel hooks decide one at a time (BEGIN IMMEDIATE): with room for two, exactly two start
  ⑥ the way round: ORBIT_MACHINE=off as a prefix or in the environment, 'machine off', a folder where Orbit is off,
    nothing measurable, a light command, another tool; the same call answered twice keeps its answer
  ⑦ the hook: the real PreToolUse entry answers with the refusal, merged with the other answers, and records it
  ⑧ tight: pressure or a nearly full disk; unknown is not tight; off is not tight
  ⑨ the supervisor and the round wake nothing while tight (machine_busy, not a reason to leave) and continue as
    before once it is not; the round learns the sizes of what runs
  ⑩ cosmos-orbit machine: shows the room and switches it

Nothing starts a model or touches the live Orbit home: the stores are temporary.
"""
import contextlib
import io
import json
import os
from pathlib import Path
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

from harness import attach, offload, patrol, supervision, wake  # noqa: E402
from harness.store import Store  # noqa: E402
from verify_living_checklist import check, FAILED, make_repo  # noqa: E402
try:
    from harness import machine  # noqa: E402
except ImportError:                 # main before this change: the checks below fail, they do not crash
    machine = None

GB = 1024 ** 3
TOTAL = 24 * GB
TYPECHECK = 'npm|pnpm|yarn|bun typecheck'


def snap(available, pressure='normal', disk=100 * GB, total=TOTAL):
    return {'total': total, 'available': available, 'pressure': pressure, 'disk_free': disk, 'source': 'fixture'}


def tsc_tree(pid=5000, gb=5.0, started=None):
    """A running npm run typecheck: npm, its shell, the tsc node process (the bulk). started: when ps says it began."""
    started = time.time() - 600 if started is None else started
    return [(pid, 1, 60 * 1024 * 1024, 'npm run typecheck', started),
            (pid + 1, pid, 1024 * 1024, 'sh -c tsc --noEmit', started),
            (pid + 2, pid + 1, int(gb * GB) - 61 * 1024 * 1024, 'node /repo/node_modules/.bin/tsc --noEmit', started)]


def payload(root, command, call, session='S-M'):
    return {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': command},
            'tool_use_id': call, 'session_id': session, 'cwd': str(root)}


def spec(out):
    return (out or {}).get('hookSpecificOutput') or {}


def refused(out):
    return spec(out).get('permissionDecision') == 'deny'


def reason(out):
    return spec(out).get('permissionDecisionReason') or ''


def fresh(base, name):
    store = Store(base / name)
    root = make_repo(base, 'repo-' + name)
    attach.set_switch(store, 'on', root)
    return store, root


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-verify-machine-'))
    if machine is None:
        check('harness/machine.py exists', False, 'not importable')
    else:
        with patch.object(wake, 'allowed', return_value=(True, 0)):
            run(base)
    print('\n' + ('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS') + ' · ' + str(base))
    return 1 if FAILED else 0


def run(base):
    print('① what is heavy')
    heavy = {'npm run typecheck': TYPECHECK, 'pnpm build': 'npm|pnpm|yarn|bun build', 'npx tsc --noEmit': 'tsc',
             'npx vitest run': 'vitest', 'cd app && npm test': 'npm|pnpm|yarn|bun test', 'python3 -m pytest -q':
             'python -m pytest|unittest', 'xcodebuild -scheme App test': 'xcodebuild', 'next build': 'next build',
             'docker compose up -d --build': 'docker build|compose up',
             'cosmos-orbit offload run -- npm run typecheck': TYPECHECK,
             "cosmos-orbit offload run --shell 'npx vitest run'": 'vitest'}
    seen = {c: machine.kind_of(c) for c in heavy}
    check('type checks, builds, suites and a command run through offload are heavy', seen == heavy,
          {c: k for c, k in seen.items() if k != heavy[c]})
    light = ['rg typecheck src', 'echo build', 'git status', 'ls -la', 'cat package.json', 'cosmos-orbit machine']
    check('…controls: a search, an echo, git, ls, cat are not', not any(machine.kind_of(c) for c in light),
          {c: machine.kind_of(c) for c in light})
    procs = {'node /repo/node_modules/.bin/tsc --noEmit': 'tsc',
             'node --max-old-space-size=8192 /repo/node_modules/typescript/bin/tsc -p .': 'tsc',
             'node /repo/node_modules/vitest/vitest.mjs run': 'vitest', 'npm exec tsc -- --noEmit': 'tsc',
             'npm run typecheck': TYPECHECK}
    seen = {a: machine.process_kind(a) for a in procs}
    check('a process is known by what ps shows: an interpreter running .../tsc, vitest.mjs, npm exec', seen == procs,
          {a: k for a, k in seen.items() if k != procs[a]})
    others = ['node /repo/node_modules/typescript/lib/tsserver.js', 'node /h/.npm/_npx/9/node_modules/.bin/playwright-mcp',
              'python3 /h/bin/cosmos-orbit hook pre-tool', '/Applications/Code.app/Contents/MacOS/Electron']
    check("…controls: an editor's tsserver, an MCP server, Orbit's own hook are not",
          not any(machine.process_kind(a) for a in others), {a: machine.process_kind(a) for a in others})
    jobs = machine.running([(1, 0, 0, 'launchd')] + tsc_tree(5000, 5.0) + [(7000, 1, 300 * 1024 * 1024, 'node /x/server.js')])
    check('a running command is its whole tree, counted once (npm with its tsc, not tsc again)',
          len(jobs) == 1 and jobs[0]['pid'] == 5000 and jobs[0]['kind'] == TYPECHECK and abs(jobs[0]['bytes'] - 5 * GB) < GB / 100,
          jobs)

    print('② kernel memory pressure')
    store, root = fresh(base, 'pressure')
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-p1'),
                       probe={'snapshot': snap(14 * GB, 'critical'), 'processes': []})
    check('critical pressure: refused even with nothing else running and memory free', refused(out)
          and 'critical' in reason(out), out)
    check('…the reason says to wait, and the way round is the user\'s to choose', 'Wait for one to finish' in reason(out)
          and 'Only if the user tells you' in reason(out), reason(out))
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-p2'),
                       probe={'snapshot': snap(9 * GB, 'warn'), 'processes': tsc_tree()})
    check('warn beside a running one with too little room past a fifth kept back: refused, the reason says warn',
          refused(out) and 'no room' in reason(out) and 'warn' in reason(out) and '4.8 GB kept' in reason(out), out)
    store.db.execute('DELETE FROM machine_grants')
    store.db.commit()
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-p2b'),
                       probe={'snapshot': snap(14 * GB, 'warn'), 'processes': tsc_tree()})
    check('…warn beside a running one with room past the fifth: it starts (was: one at a time, 309 of 663 refused '
          'in two days on a 48 GB Mac with 20 GB free)', out is None, out)
    store.db.execute('DELETE FROM machine_grants')
    store.db.commit()
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-p2c'),
                       probe={'snapshot': snap(9 * GB), 'processes': tsc_tree()})
    check('…control: the same 9 GB without pressure keeps a tenth and starts', out is None, out)
    store.db.execute('DELETE FROM machine_grants')
    store.db.commit()
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-p3'),
                       probe={'snapshot': snap(14 * GB, 'warn'), 'processes': []})
    check('…warn alone: it starts (was: every heavy command refused for as long as warn lasted)', out is None, out)
    store.close()

    print('③ one alone always starts without pressure')
    store, root = fresh(base, 'alone')
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-a1'),
                       probe={'snapshot': snap(1 * GB), 'processes': []})
    check('nothing else running, 1 GB free: it starts (waiting would wait for nothing)', out is None, out)
    store.db.execute('DELETE FROM machine_grants')
    store.db.commit()
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-a2'),
                       probe={'snapshot': snap(14 * GB, disk=3 * GB), 'processes': []})
    check('…with the disk nearly full too: a full disk does not empty by waiting', out is None, out)
    store.close()

    print('④ beside a running one')
    store, root = fresh(base, 'room')
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-r1'),
                       probe={'snapshot': snap(6 * GB), 'processes': tsc_tree(5000, 5.0)})
    learned = machine.sizes(store).get(TYPECHECK) or {}
    check('the running tree is learned: a typecheck took 5 GB here', abs((learned.get('bytes') or 0) - 5 * GB) < GB / 100,
          learned)
    check('6 GB free, 2.4 GB kept for the system, a typecheck takes 5 GB: refused, naming what runs',
          refused(out) and 'no room' in reason(out) and 'pid 5000' in reason(out) and '5.0 GB' in reason(out), out)
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-r2'),
                       probe={'snapshot': snap(16 * GB), 'processes': tsc_tree(5000, 5.0)})
    check('…16 GB free: it fits and starts (control)', out is None, out)
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-r3'),
                       probe={'snapshot': snap(16 * GB), 'processes': tsc_tree(5000, 5.0)})
    check('…the place just granted is held: 16 - 5 held - 2.4 = 8.6 GB still fits a third', out is None, out)
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-r4'),
                       probe={'snapshot': snap(16 * GB), 'processes': tsc_tree(5000, 5.0)})
    check('…a fourth does not: two places held (10 GB) leave 3.6 GB', refused(out) and '10.0 GB held' in reason(out), out)
    out = machine.gate(store.home, 'claude', payload(root, 'npx vitest run', 'c-r5'),
                       probe={'snapshot': snap(16 * GB), 'processes': tsc_tree(5000, 5.0)})
    check('a kind never measured counts an eighth of the memory: 3 GB fits the 3.6 GB left', out is None, out)
    out = machine.gate(store.home, 'claude', payload(root, 'npx vitest run', 'c-r6'),
                       probe={'snapshot': snap(16 * GB), 'processes': tsc_tree(5000, 5.0)})
    check('…the next does not (13 GB held), and the refusal says it was not measured yet', refused(out)
          and 'not measured yet' in reason(out), out)
    store.close()
    store, root = fresh(base, 'disk')
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-d1'),
                       probe={'snapshot': snap(20 * GB, disk=8 * GB), 'processes': tsc_tree()})
    check('beside a running one with 8 GB of disk free (under half of 24 GB): refused for the disk', refused(out)
          and 'disk has 8.0 GB free' in reason(out), out)
    out = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-d2'),
                       probe={'snapshot': snap(20 * GB, disk=40 * GB), 'processes': tsc_tree()})
    check('…40 GB free: it starts (control)', out is None, out)
    store.close()

    print('④b a place is held while the command can still grow, not after it ended')
    store, root = fresh(base, 'release')
    t0 = time.time()
    for i in range(4):                                   # the measured case: four one-second commands in a row
        out = machine.gate(store.home, 'claude', payload(root, 'python3 -m pytest --version', 'c-q%d' % i),
                           probe={'snapshot': snap(int(15.1 * GB)), 'processes': []}, now=t0 + i)
    out = machine.gate(store.home, 'claude', payload(root, 'python3 -m pytest -q', 'c-q4'),
                       probe={'snapshot': snap(int(15.1 * GB)), 'processes': []}, now=t0 + 5)
    check('four commands granted in 3 s, none seen running yet: their places are held and a fifth waits',
          refused(out) and '12.0 GB held' in reason(out), out)
    out = machine.gate(store.home, 'claude', payload(root, 'python3 -m pytest -q', 'c-q5'),
                       probe={'snapshot': snap(int(15.1 * GB)), 'processes': []}, now=t0 + 3 + machine.START_SECONDS + 1)
    check('…%d s later none of them runs: they ended, nothing is held, it starts (was: refused for two minutes)'
          % (machine.START_SECONDS + 1), out is None, out)
    grants = [{'kind': TYPECHECK, 'bytes': 5 * GB, 'at': t0}]
    growing = machine.running(tsc_tree(5000, 2.0, started=t0 + 1))
    check('a granted typecheck seen running at 2 GB of its 5 GB holds the 3 GB it has not grown into',
          abs(machine.held(grants, growing, t0 + 30) - 3 * GB) < GB / 100, machine.held(grants, growing, t0 + 30))
    older = machine.running(tsc_tree(6000, 2.0, started=t0 - 600))
    check('…a typecheck that was running before the grant is not its command (control): after %d s nothing is held'
          % machine.START_SECONDS, machine.held(grants, older, t0 + 30) == 0, machine.held(grants, older, t0 + 30))
    check('…before %d s a grant not seen yet holds all of it' % machine.START_SECONDS,
          machine.held(grants, [], t0 + 5) == 5 * GB)
    check('ps start times are read ([[dd-]hh:]mm:ss)', [machine._elapsed(t) for t in ('00:07', '12:34', '01:02:03', '2-00:00:01', 'x')]
          == [7, 754, 3723, 172801, None])
    live = machine.processes()
    check('…and the live process table carries them', bool(live) and all(len(r) == 5 for r in live)
          and any(r[4] is not None for r in live), (live or [])[:2])
    store.close()

    print('⑤ parallel hooks decide one at a time')
    store, root = fresh(base, 'parallel')
    machine.learn(store, [{'kind': TYPECHECK, 'bytes': 3 * GB}])
    store.close()
    script = ('import json,sys; sys.path.insert(0, %r); from harness import machine; a = json.loads(sys.argv[1]); '
              'print(json.dumps(machine.gate(a["home"], "claude", a["payload"], probe=a["probe"])))' % str(ROOT))
    probe = {'snapshot': snap(10 * GB), 'processes': []}
    procs = [subprocess.Popen([sys.executable, '-c', script, json.dumps({
        'home': str(base / 'parallel'), 'payload': payload(root, 'npm run typecheck', 'c-par%d' % i), 'probe': probe})],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(6)]
    outs = []
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=60)
        outs.append(json.loads(stdout) if stdout.strip() else {'error': stderr[-300:]})
    granted = sum(1 for o in outs if o is None)
    check('six at once, 10 GB free, 3 GB each, 2.4 GB kept: the first alone, one beside it, four refused',
          granted == 2 and sum(1 for o in outs if refused(o)) == 4, outs)
    store = Store(base / 'parallel')
    rows = store.db.execute("SELECT state, COUNT(*) n FROM machine_grants GROUP BY state").fetchall()
    check('…each decision recorded once', {r['state']: r['n'] for r in rows} == {'granted': 2, 'refused': 4},
          [dict(r) for r in rows])
    store.close()

    print('⑥ the way round, and silence where it must be')
    store, root = fresh(base, 'bypass')
    tight_probe = {'snapshot': snap(14 * GB, 'critical'), 'processes': []}
    check('ORBIT_MACHINE=off as a prefix runs it', machine.gate(store.home, 'claude', payload(
        root, 'ORBIT_MACHINE=off npm run typecheck', 'c-b1'), probe=tight_probe) is None)
    check('…in the environment too', machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-b2'),
                                                    environ={'ORBIT_MACHINE': 'off'}, probe=tight_probe) is None)
    check('…control: without it, refused', refused(machine.gate(store.home, 'claude', payload(
        root, 'npm run typecheck', 'c-b3'), probe=tight_probe)))
    machine.configure(store.home, 'off')
    check("'machine off': nothing is refused", machine.gate(store.home, 'claude', payload(
        root, 'npm run typecheck', 'c-b4'), probe=tight_probe) is None)
    machine.configure(store.home, 'on')
    check("…'machine on': refused again", refused(machine.gate(store.home, 'claude', payload(
        root, 'npm run typecheck', 'c-b5'), probe=tight_probe)))
    off_root = make_repo(base, 'repo-orbit-off')
    attach.set_switch(store, 'off', off_root)
    check('a folder where Orbit is off: silent', machine.gate(store.home, 'claude', payload(
        off_root, 'npm run typecheck', 'c-b6', session='S-OFF'), probe=tight_probe) is None)
    check('nothing measurable (another system, a failed probe): never refused on a guess', machine.gate(
        store.home, 'claude', payload(root, 'npm run typecheck', 'c-b7'), probe={'snapshot': None, 'processes': None}) is None)
    check('a light command under pressure: silent', machine.gate(store.home, 'claude', payload(
        root, 'git status', 'c-b8'), probe=tight_probe) is None)
    check('another tool (Edit): silent', machine.gate(store.home, 'claude', dict(payload(
        root, 'npm run typecheck', 'c-b9'), tool_name='Edit'), probe=tight_probe) is None)
    first = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-b10'), probe=tight_probe)
    again = machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-b10'),
                         probe={'snapshot': snap(20 * GB), 'processes': []})
    check('the same call asked twice keeps its first answer (refused stays refused)', refused(first) and refused(again),
          (first, again))
    machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-b11'), probe={'snapshot': snap(20 * GB), 'processes': []})
    held = store.db.execute("SELECT COUNT(*) FROM machine_grants WHERE state='granted'").fetchone()[0]
    machine.gate(store.home, 'claude', payload(root, 'npm run typecheck', 'c-b11'), probe={'snapshot': snap(20 * GB), 'processes': []})
    check('…a granted call asked again holds no second place', store.db.execute(
        "SELECT COUNT(*) FROM machine_grants WHERE state='granted'").fetchone()[0] == held, held)
    store.close()

    print('⑦ the hook')
    store, root = fresh(base, 'hook')
    task = attach.create(store, root, 'Type-check the export module', 'claude', 'S-H', done=['D1 the export type-checks'])
    hook_input = json.dumps(payload(root, 'npm run typecheck', 'c-h1', session='S-H'))
    printed = io.StringIO()
    with patch.object(machine, 'snapshot', return_value=snap(14 * GB, 'warn')), \
            patch.object(machine, 'processes', return_value=tsc_tree()), contextlib.redirect_stdout(printed):
        offload.pre_tool_main(store.home, 'claude', io.StringIO(hook_input))
    out = json.loads(printed.getvalue()) if printed.getvalue().strip() else None
    check('the PreToolUse entry answers with the refusal', refused(out) and 'pressure' in reason(out), printed.getvalue())
    events = [e for e in store.events(task['id']) if e['kind'] == 'machine_refused']
    check("…recorded on the session's task with what ran", len(events) == 1 and events[0]['payload'].get('why')
          and events[0]['payload']['running'][0]['pid'] == 5000, events)
    printed = io.StringIO()
    with patch.object(machine, 'snapshot', return_value=snap(14 * GB)), \
            patch.object(machine, 'processes', return_value=[]), contextlib.redirect_stdout(printed):
        offload.pre_tool_main(store.home, 'claude', io.StringIO(json.dumps(payload(root, 'npm run typecheck', 'c-h2',
                                                                                    session='S-H'))))
    check('…room: the hook says nothing (control)', not printed.getvalue().strip(), printed.getvalue())
    advise = offload.merge if hasattr(offload, 'merge') else None
    from harness.midturn import merge
    told = {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'additionalContext': 'Orbit: run the suite via offload'}}
    no = {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                 'permissionDecisionReason': 'Orbit: not started — no room'}}
    both = merge(told, no)
    check('…merged with another answer: the refusal wins and carries both texts', refused(both)
          and 'offload' in reason(both) and 'no room' in reason(both), both)
    del advise
    store.close()

    print('⑧ tight')
    home = base / 'tight'
    Store(home).close()
    check('pressure is tight', machine.tight(home, {'snapshot': snap(14 * GB, 'warn')}))
    check('the disk under half the memory is tight', machine.tight(home, {'snapshot': snap(14 * GB, disk=8 * GB)}))
    check('…room and disk: not tight (control)', not machine.tight(home, {'snapshot': snap(14 * GB)}))
    check('…little memory free but no pressure: not tight (the kernel decides when it is short)',
          not machine.tight(home, {'snapshot': snap(1 * GB)}))
    check('unknown is not tight', not machine.tight(home, {'snapshot': None}))
    machine.configure(home, 'off')
    check("'machine off' is not tight", not machine.tight(home, {'snapshot': snap(14 * GB, 'warn')}))

    print('⑨ the supervisor and the round wake nothing while tight')
    from verify_continuation_enter import Claude, stopped
    os.environ.pop('ORBIT_MACHINE', None)               # that module turns the room off for its own checks
    store, root = fresh(base, 'supervise')
    supervision.configure(store, 'auto')
    pane = Claude('%91')
    tid = stopped(store, root, 'S-T', 'Make the export robust for empty input', pane, host='claude')
    with patch.object(machine, 'snapshot', return_value=snap(14 * GB, 'critical')):
        outcome = supervision.tick(store, tid, 'S-T', pane)
    check('the supervisor: machine_busy under pressure, nothing typed', outcome == 'machine_busy' and not pane.keys(),
          (outcome, pane.keys()))
    check("…machine_busy is not a reason for the supervisor to leave (it looks again)",
          'machine_busy' not in {'disabled', 'settled', 'input_required', 'session_ended', 'no_terminal', 'unknown_session',
                                 'replaced', 'notify_only', 'send_failed', 'no_work', 'not_submitted', 'handed_off',
                                 'awaiting_answer'} and 'terminal_outcomes' in Path(supervision.__file__).read_text()
          and "'machine_busy'" not in Path(supervision.__file__).read_text().split('terminal_outcomes = {')[1].split('}')[0])
    with patch.object(machine, 'snapshot', return_value=snap(14 * GB, disk=5 * GB)):
        outcome = supervision.tick(store, tid, 'S-T', pane)
    check('…a nearly full disk: machine_busy too', outcome == 'machine_busy' and not pane.keys(), (outcome, pane.keys()))
    with patch.object(machine, 'snapshot', return_value=snap(14 * GB)):
        outcome = supervision.tick(store, tid, 'S-T', pane)
    check('…room again: continued as before (control)', outcome == 'continued' and pane.keys() == ['text', 'Enter'],
          (outcome, pane.keys()))
    store.close()

    from verify_patrol import Pane, EMPTY, open_task, mine, LATER
    os.environ.pop('ORBIT_MACHINE', None)
    store, root = fresh(base, 'round')
    supervision.configure(store, 'auto')
    tid = open_task(store, root, 'S-W', 'Make the Parquet export robust for empty input')
    pane = Pane(EMPTY)
    with patch.object(machine, 'snapshot', return_value=snap(14 * GB, 'critical')):   # 'warn' wakes (2026-12-07)
        out = mine(patrol.sweep(store, pane, at=time.time() + LATER, desktop=False), tid)
    check('the round: machine_busy under pressure, nothing typed, nobody told', out == ['machine_busy']
          and not pane.typed() and not pane.notices(), (out, pane.sent))
    with patch.object(machine, 'snapshot', return_value=snap(14 * GB)):
        out = mine(patrol.sweep(store, pane, at=time.time() + LATER, desktop=False), tid)
    check('…room again: continued, and the wait did not use up a continuation (control)', out == ['continued']
          and len(pane.typed()) == 2, (out, pane.sent))
    store.close()
    vitest = [(8000, 1, 50 * 1024 * 1024, 'npx vitest run'),
              (8001, 8000, int(2.5 * GB), 'node /repo/node_modules/vitest/vitest.mjs run'),
              (8002, 8001, int(1.5 * GB), 'node /repo/node_modules/vitest/dist/workers/forks.js')]
    with patch.object(machine, 'processes', return_value=vitest), patch.object(patrol, 'sweep', return_value=[]):
        patrol.run_forever(base / 'round', sleep=lambda seconds: None, rounds=1)
    store = Store(base / 'round')
    learned = machine.sizes(store).get('vitest') or {}
    check('each round learns what runs: a vitest with its workers took 4 GB here',
          abs((learned.get('bytes') or 0) - (4 * GB + 50 * 1024 * 1024)) < GB / 100, learned)
    store.close()

    print('⑩ cosmos-orbit machine')
    home = base / 'cli'
    Store(home).close()

    def cli(*args):
        done = subprocess.run(CLI + ['--home', str(home), 'machine'] + list(args), capture_output=True, text=True,
                              timeout=60, cwd=str(base))
        try:
            return json.loads(done.stdout)
        except ValueError:
            return {'error': (done.stderr or done.stdout)[-300:], 'code': done.returncode}
    shown = cli()
    check('shows the gate, the memory, pressure and disk measured now, what runs, sizes, recent decisions',
          shown.get('gate') == 'on' and {'measured', 'floor', 'disk_floor', 'wakes_sessions', 'running', 'sizes', 'recent'}
          <= set(shown), shown)
    shown = cli('off')
    settings = json.loads((home / 'settings.json').read_text())
    check("'machine off' switches it off and keeps it in settings.json", shown.get('gate') == 'off'
          and settings.get('machine') == {'gate': 'off'}, (shown.get('gate'), settings))
    shown = cli('on')
    settings = json.loads((home / 'settings.json').read_text())
    check("…'machine on' back to the built-in (the section removed)", shown.get('gate') == 'on' and 'machine' not in settings,
          (shown.get('gate'), settings))
    shown = cli('sideways')
    check('…a bad value is refused', 'error' in shown, shown)
    guide = subprocess.run(CLI + ['commands'], capture_output=True, text=True, timeout=60).stdout
    check('the command reference names it', 'cosmos-orbit machine' in guide, guide[-300:])


if __name__ == '__main__':
    sys.exit(main())
