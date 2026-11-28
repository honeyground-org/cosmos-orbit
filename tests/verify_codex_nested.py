#!/usr/bin/env python3
"""Model-free check of the automatic handoff in a Codex session that runs helpers and subagents (2026-11-28).

X1 a `claude -p` run a Codex session started is that session's helper: no task, and it never takes the Codex pane,
   so the Codex session is still found in its pane when its turn ends (it read as `replaced`, and nothing ran).
X2 /new typed while a Codex turn starts under it (a blocked request still opens a turn when subagents' messages
   wait) fails at once with that reason, instead of 40 s later as "no fresh Codex conversation".
Every rule has a control.
"""
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
for name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_HANDOFF_AT', 'ORBIT_HANDOFF_MIN_GROWTH'):
    os.environ.pop(name, None)
for _marker in ('CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'CLAUDE_CODE_ENTRYPOINT',
                'CMUX_PANEL_ID', 'CMUX_SURFACE_ID', 'TMUX', 'TMUX_PANE'):
    os.environ.pop(_marker, None)
from harness import attach, typist, wake  # noqa: E402
from harness.store import Store  # noqa: E402
from verify_living_checklist import check, FAILED, make_repo  # noqa: E402

CODEX = '01a2225b-codex'
PANE = {'kind': 'cmux', 'cli': '/bin/true', 'target': 'F0F9C7A2-PANE'}
HELPER_ENV = {'CODEX_THREAD_ID': CODEX, 'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli', 'CLAUDE_CODE_SESSION_ID': 'helper'}
LOGO = '\n'.join(['⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿'] * 4)


def codex_screen(body='', busy=False, logo=False):
    lines = ([LOGO] if logo else []) + [body, '']
    if busy:
        lines.append('• Working (37s • esc to interrupt) · 3 background terminals running')
    lines += ['› Ask Codex to do anything', '', '  GPT-6.2-Astra medium · ~/Development/projects']
    return '\n'.join(lines)


class Pane:
    """A Codex pane: each press of Enter after /new moves to `after`."""

    def __init__(self, before, after):
        self.now, self.after, self.pressed = before, after, []

    def press(self, argv):
        self.pressed.append(argv)
        if self.pressed and len(self.pressed) == 2:       # '/new' then Enter
            self.now = self.after
        return 0, ''

    def screen(self, terminal):
        return self.now


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-codex-nested-'))
    store = Store(base / 'home')
    run(base, store)
    print('\n' + ('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS') + ' · ' + str(base))
    return 1 if FAILED else 0


def run(base, store):
    print('X1 a claude -p run a Codex session started does not take its pane')
    check('claude -p inside a Codex session → delegated',
          attach.delegated('claude', {}, HELPER_ENV) == 'a claude -p run launched from a Codex session')
    check('control: an interactive Claude Code opened from a Codex shell attaches',
          attach.delegated('claude', {}, dict(HELPER_ENV, CLAUDE_CODE_ENTRYPOINT='cli')) is None)
    check('control: claude -p with no Codex session around it attaches',
          attach.delegated('claude', {}, {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}) is None)

    root = make_repo(base, 'repo-x1')
    attach.set_switch(store, 'on', root)
    real_detect = typist.detect
    saved = {k: os.environ.get(k) for k in list(HELPER_ENV) + ['ORBIT']}
    try:
        typist.detect = lambda env=None: dict(PANE)
        payload = {'cwd': str(root), 'source': 'startup', 'prompt': 'Implement the Android overlay and report'}
        attach.handle(store, 'session-start', dict(payload, session_id=CODEX), 'codex')
        attach.handle(store, 'prompt', dict(payload, session_id=CODEX), 'codex')
        attach.handle(store, 'stop', dict(payload, session_id=CODEX, last_assistant_message='Done for now.'), 'codex')
        check('the Codex session holds its pane', wake.resolve(store, session=CODEX)[0] == PANE,
              wake.resolve(store, session=CODEX))
        os.environ.update(HELPER_ENV)
        for event in ('session-start', 'prompt', 'stop'):
            attach.handle(store, event, dict(payload, session_id='helper-1'), 'claude')
        rows = store.db.execute('SELECT session FROM terminals WHERE target=?', (PANE['target'],)).fetchall()
        check('the helper left no row in the Codex pane', [r['session'] for r in rows] == [CODEX], [tuple(r) for r in rows])
        check('…so the Codex session is still found there when its turn ends (it read as replaced)',
              wake.resolve(store, session=CODEX) == (PANE, ''), wake.resolve(store, session=CODEX))
        check('…and the helper made no task of its own', all(
            store.get(item['id'])['data'].get('session') != 'helper-1' for item in store.list()))
        check('…said once in hooks.log with the way back', 'not attached (a claude -p run launched from a Codex session)'
              in ((store.home / 'hooks.log').read_text() if (store.home / 'hooks.log').exists() else ''))
        os.environ['CLAUDE_CODE_ENTRYPOINT'] = 'cli'
        attach.handle(store, 'session-start', dict(payload, session_id='person-1'), 'claude')
        attach.handle(store, 'prompt', dict(payload, session_id='person-1'), 'claude')
        check('control: a Claude Code a person opens in that pane takes it over (the old rule stands)',
              wake.resolve(store, session=CODEX)[1] == 'replaced', wake.resolve(store, session=CODEX))
    finally:
        typist.detect = real_detect
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    print('X2 /new refused under a running Codex turn fails at once, with that reason')
    refused = codex_screen("■ '/new' is disabled while a task is in progress.", busy=True)
    pane, clock = Pane(codex_screen('Android build passed.'), refused), Clock()
    try:
        typist.new_conversation(PANE, 40, pane.press, pane.screen, sleep=clock.sleep, clock=clock, expect=None)
        outcome = 'returned'
    except RuntimeError as error:
        outcome = str(error)
    check('a turn starts under /new → fails with the reason', 'a Codex turn is running, so /new was refused' in outcome,
          outcome)
    check('…at once, not after the 40 s wait', clock.t < 5, clock.t)
    pane, clock = Pane(codex_screen('Android build passed.'), codex_screen('Android build passed.', busy=True)), Clock()
    try:
        typist.new_conversation(PANE, 40, pane.press, pane.screen, sleep=clock.sleep, clock=clock, expect=None)
        outcome = 'returned'
    except RuntimeError as error:
        outcome = str(error)
    check('the refusal scrolled away but the turn shows → the same reason', 'turn is running' in outcome, outcome)

    old = "■ '/new' is disabled while a task is in progress.\nAndroid build passed."
    pane, clock = Pane(codex_screen(old), codex_screen('', logo=True)), Clock()
    got = typist.new_conversation(PANE, 40, pane.press, pane.screen, sleep=clock.sleep, clock=clock, expect=None)
    check('control: an old refusal on screen does not fail the next attempt; a fresh conversation is returned',
          got == PANE, got)
    pane, clock = Pane(codex_screen('Android build passed.'), codex_screen('Android build passed.')), Clock()
    try:
        typist.new_conversation(PANE, 40, pane.press, pane.screen, sleep=clock.sleep, clock=clock, expect=None)
        outcome = 'returned'
    except RuntimeError as error:
        outcome = str(error)
    check('control: /new that changes nothing still waits the full time and says so', 'no fresh Codex conversation'
          in outcome and clock.t >= 40, (outcome, clock.t))


if __name__ == '__main__':
    sys.exit(main())
