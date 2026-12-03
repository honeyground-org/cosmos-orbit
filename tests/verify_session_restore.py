#!/usr/bin/env python3
"""After a restart: the sessions it cut off, when each last worked, and the command that resumes it. Model-free,
with controls.

① a session whose last activity is older than this boot is listed as cut off; one active since is not (control)
② open is told from closed by the running hosts: its own ID, or its pane running a host while it is the pane's
   newest session; a pane whose shell alone runs is not a host (control)
③ a session a newer one followed in the same pane is not listed (it is with --followed)
④ the resume command runs where the session started (its transcript's first folder), not where it cd'd to;
   without a transcript the task's folder is the fallback (control); Codex resumes with `codex resume`
⑤ last activity is the newer of the last hook and the transcript: a turn the restart cut mid-way still counts
⑥ the first session to start after a restart is told once per boot, through the real SessionStart hook; a second
   start is not told again, a new boot is, and a boot that cut nothing off says nothing (controls)
⑦ the command line: text with the commands, and --json
⑧ asked in words ("세션 목록 보여줘"), the prompt hook answers with the list numbered and runs no turn; a number typed
   next reopens that session in a new cmux tab in the folder it started in (an open one: its tab is brought forward);
   "전부" reopens every cut-off and closed one; controls: a request for work that names sessions, words about this
   session, the same words sent again, and anything else typed after the list all go to the session
⑨ a session a signal ended (SessionEnd reason `other`: a restart from the menu, a closed terminal) is still listed,
   through the real SessionEnd hook: ended before this boot it is cut off and counted in the notice, ended since it is
   closed; controls: /exit (`prompt_input_exit`) is not listed, a signal-ended session resumed later is listed once,
   the pane lookup that wakes sessions does not see a signal-ended one, and its row is dropped after 30 days
⑩ this pane's own (2026-12-02: after a forced restart, four panes and no way to tell which session each had run): a
   fresh session started in a pane the restart cut a session off in is told that session first, through the real
   SessionStart and prompt hooks (at its start and once at its first prompt), with the command that takes it up, and
   a closed task that only reads alike is not suggested then; controls: a pane where nothing was cut off, a pane a
   session has run in since the boot, the user chose to start afresh (ORBIT_TAKE_UP=declined), a resumed session (at
   its start and at its prompt), the suggestion still made in a pane with nothing cut off, a session already open
   when this version was installed (it holds no pane; 2026-12-03: told at its next prompt) is not told and keeps the
   suggestion
⑪ `cosmos-orbit here` (text, --json, --shell, exit 1 when none; controls: another pane, another host) and
   `shell-init` (zsh and bash parse it; --install writes one block, keeps the old file, --uninstall takes it out);
   the shell function in a real pty with a fake claude and codex: yes (y, or Enter) resumes the session in the folder
   it started in, no starts afresh with ORBIT_TAKE_UP=declined, Korean or English by the locale; controls: a prompt,
   -p, a pane with nothing cut off, ORBIT_TAKE_UP=off and no terminal on stdin go straight to the CLI
⑫ the two-line ask typed into four panes on 2026-12-02 ("컴퓨터가 비정상 종료가 되었어." / "세션 리스트를 보여줘.") is
   answered with the list through the real prompt hook; control: four lines are not an ask
"""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
for name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_HANDOFF_AT', 'ORBIT_HANDOFF_MIN_GROWTH', 'CLAUDE_CODE_SESSION_ID',
             'CODEX_THREAD_ID', 'TMUX', 'TMUX_PANE', 'CMUX_SURFACE_ID', 'CMUX_PANEL_ID', 'CMUX_WORKSPACE_ID',
             'CLAUDECODE'):
    os.environ.pop(name, None)

from harness import attach  # noqa: E402
from harness.store import Store  # noqa: E402

try:
    from harness import restore  # noqa: E402
except ImportError:                # before the change: every check below fails instead of crashing
    restore = None

FAILED = []
NOW = time.time()              # the notice reads the real clock
BOOT = NOW - 3600                  # the machine came back an hour ago


def check(name, condition, detail=''):
    print(('  ok  ' if condition else '  FAIL') + ' ' + name + ((' — ' + str(detail)[:300]) if detail and not condition else ''))
    if not condition:
        FAILED.append(name)


def make_repo(base, name):
    root = base / name
    root.mkdir()
    subprocess.run(['git', '-C', str(root), 'init', '-q'], check=True)
    subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', '-C', str(root), 'commit', '-q', '--allow-empty',
                    '-m', 'init'], check=True)
    return root


def claude_transcript(path, started, moved, request):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [{'type': 'user', 'cwd': started, 'message': {'role': 'user', 'content': 'first request'}},
             {'type': 'user', 'cwd': moved, 'message': {'role': 'user', 'content': [{'type': 'tool_result'}]}},
             {'type': 'user', 'cwd': moved, 'isMeta': True, 'message': {'role': 'user', 'content': 'meta'}},
             {'type': 'user', 'cwd': moved, 'message': {'role': 'user', 'content': request}},
             {'type': 'user', 'cwd': moved, 'message': {'role': 'user', 'content': '<command-name>/x</command-name>'}}]
    path.write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
    return str(path)


def codex_rollout(path, started, request):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [{'type': 'session_meta', 'payload': {'id': 'x', 'cwd': started, 'source': 'cli'}},
             {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': request}}]
    path.write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
    return str(path)


def at(store, session, epoch, transcript=None):
    """The session's last hook at `epoch`; its transcript written then too."""
    stamp = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat()
    with store.db:
        store.db.execute('UPDATE terminals SET at=? WHERE session=?', (stamp, session))
    if transcript:
        os.utime(transcript, (epoch, epoch))


def pane(store, session, target):
    with store.db:
        store.db.execute("UPDATE terminals SET kind='cmux', target=? WHERE session=?", (target, session))


def rows(found):
    return {r['session']: r for r in found['sessions']}


def context_of(reply):
    return ((reply or {}).get('hookSpecificOutput') or {}).get('additionalContext') or ''


HERE = '[orbit] CUT OFF HERE BY THE RESTART'


def check_here(base, started, moved):
    """⑩ through the real hooks: the session the restart cut off in this pane, told to the new session there."""
    from harness import lifecycle
    other = make_repo(base, 'other10')
    sugg = make_repo(base, 'sugg10')
    store = Store(base / 'home10')
    for root in (moved, other, sugg):
        attach.set_switch(store, 'on', root)

    def hook(event, session, target, cwd=moved, host='claude', **payload):
        saved = attach._pane
        attach._pane = lambda: {'kind': 'cmux', 'cli': '/fake/cmux', 'target': target}
        try:
            return attach.handle(store, event, dict(payload, cwd=str(cwd), session_id=session), host) or {}
        finally:
            attach._pane = saved

    for name, target, cwd, words, when in (
            ('CUT', 'PANE-R', moved, 'Ship the PDF app to the stores with the new export', BOOT - 2000),
            ('CUTZ', 'PANE-Z', moved, None, BOOT - 1500),
            ('CUTD', 'PANE-D', moved, None, BOOT - 1200),
            ('CUTS', 'PANE-S', other, 'Port the parser to the new grammar', BOOT - 1000)):
        hook('session-start', name, target, cwd=cwd, source='startup')
        if words:
            hook('prompt', name, target, cwd=cwd, prompt=words)
        at(store, name, when)
    real_boot = restore.boot_time
    restore.boot_time = lambda: BOOT
    try:
        start = context_of(hook('session-start', 'NEW', 'PANE-R', source='startup'))
        check('⑩ a fresh session in the pane is told the session the restart cut off there, with its command',
              HERE in start and 'claude --resume CUT' in start and 'Ship the PDF app' in start, start[:500])
        check('⑩ … first: above the notice of what the restart cut off everywhere',
              HERE in start and '[orbit] The restart at' in start
              and start.index(HERE) < start.index('[orbit] The restart at'), start[:600])
        first = context_of(hook('prompt', 'NEW', 'PANE-R', prompt='what were we doing here'))
        check('⑩ … and once more at its first prompt', HERE in first and 'claude --resume CUT' in first, first[:400])
        second = context_of(hook('prompt', 'NEW', 'PANE-R', prompt='ok and then what'))
        check('⑩ … not at the prompts after it', HERE not in second, second[:300])
        check('⑩ control: a pane where nothing was cut off is not told',
              HERE not in context_of(hook('session-start', 'NEWQ', 'PANE-Q', source='startup')))
        again = context_of(hook('session-start', 'NEW2', 'PANE-R', source='startup'))
        check('⑩ control: a session has run in the pane since the boot: the pane moved on', HERE not in again, again[:300])
        hook('session-end', 'NEW', 'PANE-R', reason='clear')          # its row goes (§wake.note)
        hook('session-end', 'NEW2', 'PANE-R', reason='prompt_input_exit')
        gone = context_of(hook('session-start', 'NEW3', 'PANE-R', source='startup'))
        gone += context_of(hook('prompt', 'NEW3', 'PANE-R', prompt='something new'))
        check('⑩ control: … even after the sessions since the boot ended with /clear and /exit (no row left)',
              HERE not in gone, gone[:300])
        os.environ[restore.TAKE_UP_ENV] = 'declined'
        try:
            told = context_of(hook('session-start', 'NEWD', 'PANE-D', source='startup'))
            told += context_of(hook('prompt', 'NEWD', 'PANE-D', prompt='start something new'))
        finally:
            os.environ.pop(restore.TAKE_UP_ENV, None)
        check('⑩ control: the user said no and started afresh: not told', HERE not in told, told[:300])
        resumed = context_of(hook('session-start', 'OTHER-OLD', 'PANE-Z', source='resume'))
        resumed += context_of(hook('prompt', 'OTHER-OLD', 'PANE-Z', prompt='continue with the old one'))
        check('⑩ control: a session resumed in the pane was chosen: not told, at its start nor at its prompt',
              HERE not in resumed, resumed[:300])
        # The closed-task suggestion: made in a pane with nothing cut off, not in one the restart cut a session off in.
        hook('session-start', 'OLDT', 'PANE-OLD', cwd=sugg, source='startup')
        hook('prompt', 'OLDT', 'PANE-OLD', cwd=sugg, prompt='Refactor the billing export module for the invoices')
        later = (datetime.datetime.now(datetime.timezone.utc)           # closed for being idle, as the sweep would
                 + datetime.timedelta(seconds=lifecycle.IDLE_SECONDS + 600))
        lifecycle.close(store, store.session_task('OLDT')['task_id'], at=later)
        hook('session-start', 'NEWC', 'PANE-C', cwd=sugg, source='startup')
        plain = context_of(hook('prompt', 'NEWC', 'PANE-C', cwd=sugg,
                                prompt='Refactor the billing export module for the invoices again'))
        check('⑩ control: in a pane with nothing cut off, the closed task that reads alike is suggested',
              'CLOSED EARLIER HERE' in plain and HERE not in plain, plain[-400:])
        lifecycle.close(store, store.session_task('NEWC')['task_id'], at=later)
        # Open before this version: OLDRUN started in PANE-T with nothing cut off there yet in Orbit's eyes (no hold);
        # the row of the session the restart cut off there comes in after it, older than the boot.
        hook('session-start', 'OLDRUN', 'PANE-T', cwd=sugg, source='startup')
        hook('session-start', 'CUTT', 'PANE-T', cwd=other, source='startup')
        at(store, 'CUTT', BOOT - 800)
        early = context_of(hook('prompt', 'OLDRUN', 'PANE-T', cwd=sugg,
                                prompt='Refactor the billing export module for the invoices again'))
        check('⑩ control: a session already open when this version came (no hold): not told at its prompt, and the '
              'closed task that reads alike is still suggested', HERE not in early and 'CLOSED EARLIER HERE' in early,
              early[-500:])
        lifecycle.close(store, store.session_task('OLDRUN')['task_id'], at=later)
        hook('session-start', 'NEWS', 'PANE-S', cwd=sugg, source='startup')
        cut = context_of(hook('prompt', 'NEWS', 'PANE-S', cwd=sugg,
                              prompt='Refactor the billing export module for the invoices again'))
        check('⑩ in a pane the restart cut a session off in: that session, not the closed task that reads alike',
              HERE in cut and 'claude --resume CUTS' in cut and 'CLOSED EARLIER HERE' not in cut, cut[-500:])
    finally:
        restore.boot_time = real_boot
        os.environ.pop(restore.TAKE_UP_ENV, None)
        store.close()


FAKE_HOST = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['FAKE_OUT'], 'a', encoding='utf-8') as out:
    out.write(json.dumps({'name': os.path.basename(sys.argv[0]), 'argv': sys.argv[1:], 'cwd': os.getcwd(),
                          'take_up': os.environ.get('ORBIT_TAKE_UP')}) + '\\n')
'''


def check_shell(base, started, moved):
    """⑪ the command line and the shell function, in a real pty, against a fake claude and codex."""
    import pty
    import select
    boot = restore.boot_time()
    if not boot:
        check('⑪ this boot can be read', False, 'boot_time() is None')
        return
    home = base / 'home11'
    store = Store(home)
    attach.set_switch(store, 'on', moved)
    user = Path(os.environ['HOME'])
    tr = claude_transcript(user / '.claude' / 'projects' / '-launch' / 'PREV.jsonl', str(started), str(moved),
                           'ship the PDF app to the stores')
    rollout = codex_rollout(user / '.codex' / 'sessions' / '2026' / '12' / '01' / 'rollout-2026-12-01T10-00-00-PREVX.jsonl',
                            str(started), 'port the parser to the new grammar')
    saved = attach._pane
    try:
        for name, target, host, path in (('PREV', 'PANE-P', 'claude', tr), ('PREVX', 'PANE-X', 'codex', rollout)):
            attach._pane = lambda target=target: {'kind': 'cmux', 'cli': '/fake/cmux', 'target': target}
            attach.handle(store, 'session-start', {'cwd': str(moved), 'session_id': name, 'source': 'startup',
                                                   'transcript_path': path}, host)
    finally:
        attach._pane = saved
    at(store, 'PREV', boot - 600, tr)                     # worked ten minutes before this machine's real boot
    at(store, 'PREVX', boot - 500, rollout)
    store.close()

    tools = base / 'bin11'
    tools.mkdir()
    for name in ('claude', 'codex'):
        (tools / name).write_text(FAKE_HOST, encoding='utf-8')
    (tools / 'cmux').write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    (tools / 'cosmos-orbit').write_text('#!/bin/sh\nexec %s %s "$@"\n' % (sys.executable, ROOT / 'bin' / 'cosmos-orbit'),
                                        encoding='utf-8')
    for item in tools.iterdir():
        item.chmod(0o755)
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(('LC_', 'ORBIT'))}
    base_env.update(HARNESS_HOME=str(home), PATH=str(tools) + os.pathsep + os.environ.get('PATH', ''),
                    CMUX_BUNDLED_CLI_PATH=str(tools / 'cmux'), LANG='ko_KR.UTF-8')
    orbit = [sys.executable, str(ROOT / 'bin' / 'cosmos-orbit'), '--home', str(home)]

    def cli(*args, **env):
        return subprocess.run(orbit + list(args), capture_output=True, text=True, env=dict(base_env, **env))

    out = cli('here', '--pane', 'PANE-P', '--json')
    try:
        found = (json.loads(out.stdout) or {}).get('session') or {}
    except ValueError:
        found = {}
    check('⑪ here --json: the session the restart cut off in that pane, with its command', out.returncode == 0
          and found.get('session') == 'PREV' and found.get('resume') == 'cd %s && claude --resume PREV' % started,
          out.stdout[:300] + out.stderr[-300:])
    out = cli('here', CMUX_PANEL_ID='PANE-P')
    check('⑪ here (text) in the pane it runs in', out.returncode == 0 and 'claude --resume PREV' in out.stdout
          and 'ship the PDF app' in out.stdout, out.stdout[:300] + out.stderr[-300:])
    out = cli('here', '--pane', 'PANE-P', '--shell')
    said = out.stdout.splitlines()
    check('⑪ here --shell: session, folder, what it was doing, the question (Korean locale)', out.returncode == 0
          and said[:2] == ['PREV', str(started)] and 'ship the PDF app' in said[2] and said[3] == '이어서 열까요? [Y/n]', said)
    check('⑪ control: a pane where nothing was cut off: exit 1, nothing printed for the shell',
          cli('here', '--pane', 'PANE-NONE', '--shell').returncode == 1 and
          not cli('here', '--pane', 'PANE-NONE', '--shell').stdout.strip())
    check('⑪ control: --host codex in a pane whose cut-off session is Claude Code: exit 1',
          cli('here', '--pane', 'PANE-P', '--host', 'codex').returncode == 1)
    check('⑪ control: not in a pane: exit 1', cli('here').returncode == 1)

    script = cli('shell-init').stdout
    path = base / 'take-up.sh'
    path.write_text(script, encoding='utf-8')
    parsed = [subprocess.run([shell, '-n', str(path)], capture_output=True, text=True) for shell in ('zsh', 'bash')]
    check('⑪ shell-init prints a function zsh and bash both parse', 'function claude' in script and
          all(p.returncode == 0 for p in parsed), [p.stderr for p in parsed])
    rc_home = base / 'rc-home'
    rc_home.mkdir()
    (rc_home / '.zshrc').write_text('export KEEP=1\n', encoding='utf-8')
    first = cli('shell-init', 'zsh', '--install', HOME=str(rc_home))
    second = cli('shell-init', 'zsh', '--install', HOME=str(rc_home))
    rc = (rc_home / '.zshrc').read_text(encoding='utf-8')
    kept = list(rc_home.glob('.zshrc.bak-orbit-*'))
    check('⑪ --install: one sourcing block, the old content kept, the old file beside it, a second install changes '
          'nothing', first.returncode == 0 and second.returncode == 0 and rc.count(restore.RC_BEGIN) == 1
          and rc.startswith('export KEEP=1\n') and len(kept) == 1 and '"changed": false' in second.stdout
          and (home / 'shell' / restore.SHELL_FILE).read_text(encoding='utf-8') == restore.SHELL_SCRIPT,
          (first.stdout + first.stderr)[-300:] + rc)
    cli('shell-init', 'zsh', '--uninstall', HOME=str(rc_home))
    check('⑪ --uninstall takes the block out and leaves the rest',
          (rc_home / '.zshrc').read_text(encoding='utf-8') == 'export KEEP=1\n',
          (rc_home / '.zshrc').read_text(encoding='utf-8'))

    record = base / 'fake-hosts.jsonl'

    def typed(line, answer=None, shell='zsh', tty=True, **env):
        """Runs \`line\` in a shell with the function sourced; answers the question when it is asked."""
        if record.exists():
            record.unlink()
        environment = dict(base_env, FAKE_OUT=str(record), CMUX_PANEL_ID='PANE-P')
        environment.update(env)
        argv = ([shell, '-f'] if shell == 'zsh' else [shell, '--noprofile', '--norc']) + ['-c', '. %s; %s' % (path, line)]
        shown = b''
        if not tty:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, env=environment, cwd=str(base),
                                  timeout=60)
            shown = done.stdout
        else:
            master, slave = pty.openpty()
            proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=environment, cwd=str(base))
            os.close(slave)
            sent = False
            deadline = time.time() + 60
            while time.time() < deadline:
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    shown += chunk
                    if answer is not None and not sent and b'[Y/n]' in shown:
                        os.write(master, answer.encode('utf-8') + b'\r')
                        sent = True
                elif proc.poll() is not None:
                    break
            proc.wait(timeout=10)
            os.close(master)
        calls = [json.loads(x) for x in record.read_text(encoding='utf-8').splitlines()] if record.exists() else []
        return shown.decode('utf-8', 'replace'), calls

    where = os.path.realpath(str(started))
    shown, calls = typed('claude', 'y')
    check('⑪ \`claude\` in the pane asks, in Korean, what it was doing', '이어서 열까요? [Y/n]' in shown
          and 'ship the PDF app' in shown, shown[-400:])
    check('⑪ … yes resumes that session in the folder it started in', [(c['name'], c['argv'], c['cwd']) for c in calls]
          == [('claude', ['--resume', 'PREV'], where)], calls)
    shown, calls = typed('claude --dangerously-skip-permissions', '')
    check('⑪ … Enter is yes, and the flags go along', [(c['argv'], c['cwd']) for c in calls]
          == [(['--resume', 'PREV', '--dangerously-skip-permissions'], where)], (calls, shown[-300:]))
    shown, calls = typed('claude', 'n')
    check('⑪ … no starts afresh here, and says so to the hooks (ORBIT_TAKE_UP=declined)',
          [(c['argv'], c['take_up'], c['cwd']) for c in calls] == [([], 'declined', os.path.realpath(str(base)))], calls)
    shown, calls = typed('claude', 'y', shell='bash', LANG='en_US.UTF-8')
    check('⑪ bash, English locale: asked in English, yes resumes', 'Take it up again? [Y/n]' in shown
          and [c['argv'] for c in calls] == [['--resume', 'PREV']], (calls, shown[-300:]))
    shown, calls = typed('codex', 'y', CMUX_PANEL_ID='PANE-X')
    check('⑪ \`codex\` in its pane: codex resume, in the folder it started in',
          [(c['name'], c['argv'], c['cwd']) for c in calls] == [('codex', ['resume', 'PREVX'], where)], (calls, shown[-300:]))
    for line, env, why in (('claude -p hi', {}, 'a -p run'), ('claude "fix the login"', {}, 'a prompt'),
                           ('claude', {'CMUX_PANEL_ID': 'PANE-NONE'}, 'a pane where nothing was cut off'),
                           ('claude', {'ORBIT_TAKE_UP': 'off'}, 'ORBIT_TAKE_UP=off')):
        shown, calls = typed(line, 'y', **env)
        check('⑪ control: %s goes straight to the CLI' % why, '[Y/n]' not in shown and len(calls) == 1
              and '--resume' not in calls[0]['argv'], (calls, shown[-300:]))
    shown, calls = typed('claude', tty=False)
    check('⑪ control: no terminal on stdin goes straight to the CLI', '[Y/n]' not in shown and len(calls) == 1
          and calls[0]['argv'] == [], (calls, shown[-300:]))
    # The user started afresh in the pane and ended that session with /exit: its row is gone, the pane has moved on.
    store = Store(home)
    saved = attach._pane
    attach._pane = lambda: {'kind': 'cmux', 'cli': '/fake/cmux', 'target': 'PANE-P'}
    try:
        for event, extra in (('session-start', {'source': 'startup'}), ('session-end', {'reason': 'prompt_input_exit'})):
            attach.handle(store, event, dict(extra, cwd=str(moved), session_id='FRESH'), 'claude')
    finally:
        attach._pane = saved
        store.close()
    shown, calls = typed('claude', 'y')
    check('⑪ control: a session started in the pane since the restart (ended with /exit): no question',
          '[Y/n]' not in shown and [c['argv'] for c in calls] == [[]] and cli('here', '--pane', 'PANE-P').returncode == 1,
          (calls, shown[-300:]))


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-restore-'))
    home = base / 'user'
    os.environ['HOME'] = str(home)                       # the hosts' usual transcript places live here
    store = Store(base / 'home')
    if restore is None:
        check('harness.restore exists', False, 'module missing')
        print('\nFAIL ' + ', '.join(FAILED))
        return 1
    started = make_repo(base, 'launch')
    moved = make_repo(base, 'moved')
    attach.set_switch(store, 'on', moved)

    def hook(event, session, host='claude', **payload):
        return attach.handle(store, event, dict(payload, cwd=str(moved), session_id=session), host)

    tr_a = claude_transcript(home / '.claude' / 'projects' / '-launch' / 'A.jsonl', str(started), str(moved),
                             'finish the login page')
    hook('session-start', 'A', source='startup', transcript_path=tr_a)
    hook('prompt', 'A', prompt='Build the login page with email and password fields', transcript_path=tr_a)
    for name in ('B', 'C', 'D', 'E', 'G', 'N'):
        hook('session-start', name, source='startup')
    tr_f = codex_rollout(home / '.codex' / 'sessions' / '2026' / '11' / '20' / 'rollout-2026-11-20T10-00-00-F.jsonl',
                         str(started), 'port the parser')
    hook('session-start', 'F', host='codex', source='startup')     # no transcript_path: found in the usual place

    at(store, 'A', BOOT - 7200, tr_a)                    # worked two hours before the restart
    at(store, 'B', NOW - 600)                            # since boot, its pane runs a host
    pane(store, 'B', 'PANE-B')
    at(store, 'C', NOW - 900)                            # since boot, nothing runs it
    pane(store, 'C', 'PANE-C')
    at(store, 'D', BOOT - 9000)                          # followed by E in the same pane
    pane(store, 'D', 'PANE-D')
    at(store, 'E', BOOT - 8000)
    pane(store, 'E', 'PANE-D')
    at(store, 'F', BOOT - 5000, tr_f)
    at(store, 'G', NOW - 10 * 86400)                     # older than the window
    at(store, 'N', NOW - 300)                            # since boot, its own ID still carried
    pane(store, 'N', 'PANE-N')
    hook('session-start', 'H', source='startup')
    at(store, 'H', BOOT - 3000)                          # cut off in a pane whose name comes back after the restart
    pane(store, 'H', 'PANE-H')
    hook('session-start', 'I', source='startup')
    at(store, 'I', NOW - 1200)                           # the first session in that pane after the restart
    pane(store, 'I', 'PANE-H')

    env = ['/bin/zsh TERM=x CMUX_PANEL_ID=PANE-C',                              # a shell alone: no host
           'node mcp.js CLAUDE_CODE_SESSION_ID=OLD-ID CMUX_PANEL_ID=PANE-B',   # a host under its first ID
           'python3 brain CLAUDE_CODE_SESSION_ID=N CMUX_PANEL_ID=PANE-ELSE']
    running = restore.live(env)
    check('② live() reads session IDs and the panes that run a host', running == ({'OLD-ID', 'N'}, {'PANE-B', 'PANE-ELSE'}),
          running)

    found = restore.sessions(store, boot=BOOT, now=NOW, running=running)
    got = rows(found)
    check('① a session older than this boot is cut off', got.get('A', {}).get('state') == 'interrupted', got.get('A'))
    check('① a Codex session older than this boot is cut off', got.get('F', {}).get('state') == 'interrupted', got.get('F'))
    check('① control: a session active since this boot is not cut off', got.get('C', {}).get('state') != 'interrupted',
          got.get('C'))
    check('② its pane runs a host and it is the newest there: open', got.get('B', {}).get('state') == 'open', got.get('B'))
    check('② its own ID is carried: open', got.get('N', {}).get('state') == 'open', got.get('N'))
    check('② control: its pane runs only a shell: closed', got.get('C', {}).get('state') == 'closed', got.get('C'))
    unknown = rows(restore.sessions(store, boot=BOOT, now=NOW, running=False))
    check('② control: processes not read: since boot, neither open nor closed',
          unknown.get('B', {}).get('state') == 'since_boot', unknown.get('B'))
    check('③ a session followed in its pane is not listed', 'D' not in got and 'E' in got, sorted(got))
    check('③ a pane name reused after the restart: the session cut off there is still listed, as cut off',
          got.get('H', {}).get('state') == 'interrupted' and 'I' in got, (got.get('H'), sorted(got)))
    followed = rows(restore.sessions(store, boot=BOOT, now=NOW, running=running, followed=True))
    check('③ … it is with --followed', followed.get('D', {}).get('state') == 'followed', followed.get('D'))
    check('the window: a session older than 7 days is not listed', 'G' not in got, sorted(got))
    check('the window: --days 0 lists it',
          'G' in rows(restore.sessions(store, days=0, boot=BOOT, now=NOW, running=running)))

    a = got.get('A', {})
    check('④ the task row says where it cd\'d to (the trap)', a.get('task') and store.get(a['task'])['workspace'] == str(moved.resolve()),
          a.get('task'))
    check('④ resume runs where it started', a.get('resume') == 'cd %s && claude --resume A' % started, a.get('resume'))
    check('④ control: no transcript, the task\'s folder', (got.get('B') or {}).get('folder') in (None, str(moved)),
          got.get('B'))
    f = got.get('F', {})
    check('④ Codex: codex resume, in its rollout\'s folder', f.get('resume') == 'cd %s && codex resume F' % started,
          f.get('resume'))
    check('the task and its goal are shown', 'login page' in (a.get('goal') or ''), a.get('goal'))
    check('the last request is read from the transcript (not a tool result, a meta line or a command)',
          a.get('last_request') == 'finish the login page' and f.get('last_request') == 'port the parser',
          (a.get('last_request'), f.get('last_request')))

    os.utime(tr_a, (BOOT - 60, BOOT - 60))               # the turn went on after its last hook, until the restart
    late = rows(restore.sessions(store, boot=BOOT, now=NOW, running=running)).get('A', {})
    stamp = datetime.datetime.fromisoformat(late.get('last_at', '1970-01-01T00:00:00+00:00')).timestamp()
    check('⑤ last activity is the transcript\'s, when newer than the last hook', abs(stamp - (BOOT - 60)) < 1, late)

    text = restore.text(restore.sessions(store, boot=BOOT, now=NOW, running=running))
    check('the text groups by state and gives each command', 'Cut off by the restart' in text and
          '$ cd %s && claude --resume A' % started in text and 'Open now' in text, text[:400])

    # ⑥ the notice, through the real SessionStart hook
    real_boot = restore.boot_time
    try:
        restore.boot_time = lambda: BOOT
        real_pane = attach._pane
        attach._pane = lambda: {'kind': 'cmux', 'cli': '/fake/cmux', 'target': 'PANE-H'}   # opened where H was cut off
        try:
            reply = hook('session-start', 'S1', source='startup')
        finally:
            attach._pane = real_pane
        context = ((reply or {}).get('hookSpecificOutput') or {}).get('additionalContext') or ''
        check('⑥ the first session after a restart is told, counting the one cut off in its own pane',
              'cut off 4 sessions' in context and 'cosmos-orbit sessions' in context and '세션 목록 보여줘' in context,
              context[:400])
        reply = hook('session-start', 'S2', source='startup')
        context = ((reply or {}).get('hookSpecificOutput') or {}).get('additionalContext') or ''
        check('⑥ control: the next start is not told again', 'cut off' not in context, context[:300])
        restore.boot_time = lambda: BOOT + 60
        reply = hook('session-start', 'S3', source='startup')
        context = ((reply or {}).get('hookSpecificOutput') or {}).get('additionalContext') or ''
        check('⑥ a new boot is told again', 'cut off' in context, context[:300])
        restore.boot_time = lambda: BOOT - 86400 * 30        # a boot before everything: nothing was cut off
        check('⑥ control: a boot that cut nothing off says nothing', restore.notice(store, 'S4') == '')
    finally:
        restore.boot_time = real_boot

    out = subprocess.run([sys.executable, str(ROOT / 'bin' / 'cosmos-orbit'), '--home', str(base / 'home'), 'sessions',
                          '--days', '0', '--json'], capture_output=True, text=True, env=dict(os.environ))
    try:
        listed = json.loads(out.stdout)
    except ValueError:
        listed = {}
    check('⑦ cosmos-orbit sessions --json', out.returncode == 0 and any(r['session'] == 'A' for r in listed.get('sessions', [])),
          out.stderr[-300:] or out.stdout[:300])
    out = subprocess.run([sys.executable, str(ROOT / 'bin' / 'cosmos-orbit'), '--home', str(base / 'home'), 'sessions',
                          '--days', '0'], capture_output=True, text=True, env=dict(os.environ))
    check('⑦ cosmos-orbit sessions (text)', out.returncode == 0 and 'claude --resume A' in out.stdout, out.stderr[-300:])

    # ⑧ asked in words, through the real prompt hook
    for words in ('세션 목록 보여줘', '세션 리스트 보여줘', '세션을 이어서 하고 싶어 세션 내용을 다 보여줘', '끊긴 세션 다시 열어줘',
                  '세션 이어서 하고 싶어', 'show my sessions', '세션들 보여줘'):
        check('⑧ asks: ' + words, restore.asks(words))
    for words in ('세션 목록 기능 만들어줘', '이 세션에서 이어서 해줘', 'Build the session list page', '이어서 해줘',
                  '세션 목록을 보여 주는 화면을 고쳐줘', '세션 ' * 30 + '목록 보여줘'):
        check('⑧ control: not asking: ' + words[:30], not restore.asks(words))
    calls = []
    cmux = {'kind': 'cmux', 'cli': '/fake/cmux', 'target': 'PANE-Q'}
    saved = (restore.live, restore.boot_time, restore._terminal, restore._run)
    try:
        restore.live = lambda environments=None: running
        restore.boot_time = lambda: BOOT
        restore._terminal = lambda: cmux
        restore._run = lambda argv: (calls.append(argv) or (0, 'OK workspace:9'))

        def ask(words, session='Q'):
            return hook('prompt', session, prompt=words) or {}

        def offered(session='Q'):
            return [r['session'] for r in (json.loads(store.preference(restore.OFFER_KEY + session) or 'null') or {}).get('rows', [])]

        reply = ask('세션 목록 보여줘')
        reason = reply.get('reason') or ''
        order = offered()
        check('⑧ the list answers in plain Korean and runs no turn', reply.get('decision') == 'block' and
              '재부팅으로 끊긴 세션' in reason and '번호를 입력하면' in reason and ' 1  ' in reason, reason[:500])
        check('⑧ the list starts no task', not (store.session_task('Q') or {'task_id': ''})['task_id'],
              store.session_task('Q'))
        check('⑧ the ones to reopen come first, the open ones last, this session not at all',
              order and order[-1] in ('B', 'N') and order[0] in ('A', 'F') and 'Q' not in order and 'D' not in order, order)
        number = order.index('A') + 1
        reply = ask('세션 목록 보여줘%d' % number)          # Claude Code put the blocked words back; the number after them
        made = [c for c in calls if 'new-workspace' in c]
        check('⑧ a number reopens it in a new cmux tab, in the folder it started in',
              made and made[-1][made[-1].index('--cwd') + 1] == str(started)
              and made[-1][made[-1].index('--command') + 1] == 'claude --resume A', made)
        check('⑧ … and says so', '새 탭에서 열었습니다' in (reply.get('reason') or ''), reply.get('reason'))
        calls.clear()
        ask('세션 목록 보여줘')
        reply = ask(str(offered().index('B') + 1) if 'B' in offered() else '0')
        check('⑧ an open session is not opened twice: its tab comes forward',
              calls and calls[-1][1:] == ['focus-panel', '--panel', 'PANE-B'] and
              not any('new-workspace' in c for c in calls), calls)
        calls.clear()
        ask('세션 목록 보여줘')
        listed = json.loads(store.preference(restore.OFFER_KEY + 'Q'))['rows']
        reply = ask('전부')
        made = [c for c in calls if 'new-workspace' in c]
        opened = sorted(c[c.index('--command') + 1].split()[-1] for c in made)
        meant = sorted(r['session'] for r in listed if r['state'] != 'open')
        check('⑧ "전부" reopens every cut-off and closed one, and no open one',
              opened == meant and {'A', 'C', 'F'} <= set(opened) and not {'B', 'N'} & set(opened), (opened, meant))
        check('⑧ … only the last takes the focus',
              [c[c.index('--focus') + 1] for c in made] == ['false'] * (len(made) - 1) + ['true'], made)
        calls.clear()
        ask('세션 목록 보여줘')
        check('⑧ control: the same words again go to the session', not ask('세션 목록 보여줘').get('decision'))
        ask('세션 목록 보여줘')
        check('⑧ control: anything else after the list goes to the session', not ask('그냥 계속 해줘').get('decision'))
        check('⑧ control: … and a number after that is no pick', not ask('1').get('decision') and not calls, calls)
        plain = base / 'folder-of-repos'                  # where the hosts are launched: not a repository
        plain.mkdir()
        fresh = lambda: attach.handle(store, 'prompt', {'cwd': str(plain), 'session_id': 'P', 'prompt': '세션 목록 보여줘'},
                                      'claude') or {}
        check('⑧ control: a folder Orbit is off for stays silent', not fresh().get('decision'))
        attach.set_switch(store, 'on', plain)
        reply = fresh()
        check('⑧ a fresh session outside any repository, with no task yet, is answered too (after a restart)',
              reply.get('decision') == 'block' and '재부팅으로 끊긴 세션' in (reply.get('reason') or ''), reply)
        restore._terminal = lambda: None
        reply = ask('show my sessions', session='R')
        check('⑧ in English when asked in English', 'Cut off by the restart' in (reply.get('reason') or ''), reply)
        reply = ask(str(offered('R').index('A') + 1), session='R')
        check('⑧ no terminal to open a tab in: the command to paste', 'cd %s && claude --resume A' % started
              in (reply.get('reason') or '') and not calls, reply)
        restore._terminal = lambda: cmux
        restore._run = lambda argv: (1, 'socket refused')
        ask('세션 목록 보여줘', session='T')
        reply = ask(str(offered('T').index('A') + 1), session='T')
        check('⑧ cmux refuses: told, with the command to run by hand', 'socket refused' in (reply.get('reason') or '')
              and 'claude --resume A' in (reply.get('reason') or ''), reply)
    finally:
        restore.live, restore.boot_time, restore._terminal, restore._run = saved

    # ⑨ a signal ended it: SessionEnd with reason `other` (2026-11-23: the session working before the restart was
    # signalled 42 s before the new boot and was missing from the list)
    store9 = Store(base / 'home9')
    attach.set_switch(store9, 'on', moved)

    def hook9(event, session, **payload):
        return attach.handle(store9, event, dict(payload, cwd=str(moved), session_id=session), 'claude')

    def ended_at(session, epoch):
        stamp = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat()
        try:
            with store9.db:
                store9.db.execute('UPDATE ended_terminals SET at=? WHERE session=?', (stamp, session))
        except Exception:          # noqa: BLE001 - before the change there is no such table: the checks below fail
            pass

    real_pane = attach._pane
    try:
        for name, target in (('SIG', 'PANE-S'), ('EXIT', 'PANE-X'), ('SIG2', 'PANE-S2'), ('BACK', 'PANE-K'), ('OLD', 'PANE-O')):
            attach._pane = lambda target=target: {'kind': 'cmux', 'cli': '/fake/cmux', 'target': target}
            hook9('session-start', name, source='startup')
            hook9('prompt', name, prompt='work in ' + name)
        hook9('session-end', 'SIG', reason='other')
        ended_at('SIG', BOOT - 42)                       # the shutdown signalled it 42 s before the new boot
        hook9('session-end', 'EXIT', reason='prompt_input_exit')
        hook9('session-end', 'SIG2', reason='other')
        ended_at('SIG2', NOW - 600)                      # since this boot: its terminal was closed
        hook9('session-end', 'BACK', reason='other')
        ended_at('BACK', BOOT - 100)
        attach._pane = lambda: {'kind': 'cmux', 'cli': '/fake/cmux', 'target': 'PANE-K2'}
        hook9('session-start', 'BACK', source='resume')  # the user resumed it after the restart
    finally:
        attach._pane = real_pane
    got9 = rows(restore.sessions(store9, boot=BOOT, now=NOW, running=({'BACK'}, set())))
    check('⑨ a signal ended it before this boot: listed as cut off', got9.get('SIG', {}).get('state') == 'interrupted',
          (got9.get('SIG'), sorted(got9)))
    check('⑨ … with its folder and resume command', (got9.get('SIG') or {}).get('resume', '').endswith('claude --resume SIG')
          and (got9.get('SIG') or {}).get('pane') == 'PANE-S', got9.get('SIG'))
    check('⑨ a signal ended it since this boot: closed', got9.get('SIG2', {}).get('state') == 'closed', got9.get('SIG2'))
    unknown9 = rows(restore.sessions(store9, boot=BOOT, now=NOW, running=False))
    check('⑨ … closed even when processes are not read (its host reported the end)',
          unknown9.get('SIG2', {}).get('state') == 'closed', unknown9.get('SIG2'))
    check('⑨ control: /exit is the user\'s own end: not listed', 'EXIT' not in got9, sorted(got9))
    check('⑨ control: resumed after the signal: listed once, as open in its new pane',
          got9.get('BACK', {}).get('state') == 'open' and got9.get('BACK', {}).get('pane') == 'PANE-K2', got9.get('BACK'))
    told = restore.notice(store9, 'Z', boot=BOOT, now=NOW)
    check('⑨ the notice after the restart counts it', 'cut off 1 session' in told, told[:300])
    from harness import wake
    found = wake.resolve(store9, session='SIG')
    check('⑨ control: waking does not see a signal-ended session', not found[0], found)
    check('⑨ control: nor does the pane lookup', not wake.resolve(store9, surface='PANE-S')[0])
    hook9('session-end', 'OLD', reason='other')
    ended_at('OLD', NOW - 31 * 86400)
    attach._pane = lambda: {'kind': 'cmux', 'cli': '/fake/cmux', 'target': 'PANE-Y'}
    try:
        hook9('session-start', 'LATER', source='startup')
        hook9('session-end', 'LATER', reason='other')    # any later end drops rows older than 30 days
    finally:
        attach._pane = real_pane
    try:
        kept = [r[0] for r in store9.db.execute('SELECT session FROM ended_terminals')]
    except Exception:              # noqa: BLE001 - before the change there is no such table
        kept = []
    check('⑨ a signal-ended row is dropped after 30 days', 'OLD' not in kept and 'SIG' in kept and 'LATER' in kept, kept)
    store9.close()

    check_here(base, started, moved)
    check_shell(base, started, moved)

    # ⑫ the two-line ask of 2026-12-02, through the real prompt hook
    two = '컴퓨터가 비정상 종료가 되었어.\n세션 리스트를 보여줘.'
    check('⑫ two lines: still an ask', restore.asks(two))
    check('⑫ control: four lines are not an ask', not restore.asks('a\nb\nc\n세션 리스트를 보여줘.'))
    saved = (restore.live, restore.boot_time, restore._terminal)
    try:
        restore.live = lambda environments=None: running
        restore.boot_time = lambda: BOOT
        restore._terminal = lambda: None
        reply = hook('prompt', 'TWO', prompt=two) or {}
        check('⑫ … answered with the list, and no turn runs', reply.get('decision') == 'block'
              and '재부팅으로 끊긴 세션' in (reply.get('reason') or ''), reply)
    finally:
        restore.live, restore.boot_time, restore._terminal = saved

    store.close()
    print('\n' + ('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS') + ' · ' + str(base))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
