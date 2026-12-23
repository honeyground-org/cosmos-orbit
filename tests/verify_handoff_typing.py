#!/usr/bin/env python3
"""Model-free check that an automatic handoff waits while the user is typing, and never erases what they typed.

Why (measured 2026-12-23 09:49 KST, a 332k session): the user was putting an answer together in the
input when a helper's message arrived. Orbit's prompt hook blocked that message to hand off, and the Claude Code mod
emptied the input before its /clear: the answer was gone. Replayed with synthetic data:

  ① the mod says a draft is in the input: no handoff on that prompt, past the ceiling too; the user's own message then
    hands off with its text (control: no draft, handed off at once)
  ② without the mod the pane is read, and no ctrl+u is sent for a message the user did not send
  ③ the typist looks again just before it types, and stops on the user's words with no key pressed; words typed after any
    one of its keys, from the first ctrl+u to the last, stay in the input (a box that ctrl+u really empties)
  ④ the mod itself (claude plugin test, when Claude Code is installed)

Nothing types into a terminal or starts a model: the store is a temporary folder, the terminal and typist are fakes.
"""
import itertools
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_handoff_retry import CLI, FAILED, ROOT, check, end_turn, make_repo, state_of, tell, turn  # noqa: E402
from harness import attach, continuity, typist, wake  # noqa: E402
from harness.store import Store  # noqa: E402

TMUX = {'kind': 'tmux', 'cli': 'tmux', 'target': '%1'}
CMUX = {'kind': 'cmux', 'cli': 'cmux', 'target': 'PANEL-T'}
HELPER = '<agent-message from="helper">The tests pass.</agent-message>'
RULE = '─' * 60
FREE = getattr(typist, 'input_free', None)


def screen(text=''):
    return 'an answer\n%s\n❯ %s\n%s\n  auto mode on\n' % (RULE, text, RULE)


class Box:
    """Claude Code's input as measured (2.1.355, tmux): ctrl+u takes the text of the last row, or the line break before
    it, and many in one write are taken for a paste; "/" opens a menu under the box; Enter sends what stands there. cmux
    refuses an unforced write while a draft stands there that it did not type. `draft` is typed by the user right after
    the write number `after`; `late`: the screen shows a write only a wait later."""

    def __init__(self, terminal, rows, draft='', after=None, late=False):
        self.kind, self.rows, self.draft, self.after, self.late = terminal['kind'], list(rows), draft, after, late
        self.keys, self.sent, self.own, self.old = [], [], '', None

    def key(self, argv):
        self.old, code = list(self.rows), 0
        times = argv.count('C-u') or argv[-1].count('\x15')
        name = 'ctrl+u' if times else {'enter': 'Enter'}.get(argv[-1], argv[-1])
        if self.kind == 'cmux' and '--force' not in argv and self.rows not in ([''], [self.own]):
            code = 1
        elif name == 'ctrl+u':
            for _ in range(times if times < 32 else 0):
                if self.rows[-1]:
                    self.rows[-1] = ''
                elif len(self.rows) > 1:
                    self.rows.pop()
        elif name == 'Enter':
            self.sent.append('\n'.join(self.rows))
            self.rows, self.own = [''], ''
        else:
            self.rows[-1] += name
            self.own = name
        self.keys.append(name)
        if len(self.keys) == self.after:
            self.rows[-1] += self.draft
        return code

    def screen(self, where=None):
        rows = self.old if self.late and self.old else self.rows
        return screen('\n  '.join(rows)) + ('' if rows[0][:1] != '/' else RULE.join(('', '\n  ❯ /clear    Start a new session\n')))

    def wait(self, seconds):
        self.old = None

    def play(self, terminal, request):
        try:
            typist.run(terminal, typist.handoff_steps('claude', typist.clear_presses(request), request=request), runner=self.key,
                       sleep=self.wait, adopted=lambda: self.wait(1) or True, clock=itertools.count().__next__, screen=self.screen)
        except RuntimeError as error:
            return str(error)


def deferred(store, tid):
    return [e['payload'] for e in store.events(tid) if e['kind'] == 'handoff_deferred']


def say_typing(store, session):
    return subprocess.run(CLI + ['--home', str(store.home), 'handoff-claim', '--session', session, '--typing'],
                          capture_output=True, text=True, timeout=60).returncode


def blocked(reply):
    return (reply or {}).get('decision') == 'block'


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-handoff-typing-'))
    store = Store(base / 'home')
    typed, pane = [], {'screen': screen()}
    typist.detect = lambda env=None: TMUX
    typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
    typist.read_pane = lambda terminal, where, run=None: pane['screen']
    continuity.set_handoff_mode(store, 'auto')

    def ready(name, session, mod=True):
        root = make_repo(base, name)
        attach.set_switch(store, 'on', root)
        tid, pay = tell(store, root, base, session)
        if mod:
            continuity.mod_hello(store, session)
        return tid, pay

    def prompt(pay, text, **more):
        return attach.handle(store, 'prompt', dict(pay, prompt=text, **more), 'claude')
    try:
        print('① the mod says the user is typing')
        tid, pay = ready('repo-t', 't1')
        check('the mod can say so (handoff-claim --typing)', say_typing(store, 't1') == 0)
        out = prompt(pay, HELPER)
        check('a helper message over a draft goes through: no handoff starts', not blocked(out) and not typed, out)
        check('…the ledger says the handoff waits and why', deferred(store, tid) and 'the user is typing' in deferred(store, tid)[-1]['reason'],
              deferred(store, tid))
        check('…the handoff is still ready', continuity.handoff_ready(state_of(store, tid)), state_of(store, tid))
        end_turn(store, pay)
        out = prompt(pay, 'Add CSV export for the report')
        check("the user's own message, seconds later, hands off and is carried (the word was used once)", blocked(out)
              and store.get(tid)['data']['carried_prompt']['text'] == 'Add CSV export for the report', out)
        tid_c, pay_c = ready('repo-c', 'c1')
        out = prompt(pay_c, HELPER)
        check('no draft: the helper message hands off at once (control)', blocked(out) and state_of(store, tid_c).get('state') == 'auto', out)
        tid_x, pay_x = ready('repo-x', 'x1')
        turn(pay_x['transcript_path'], 700_000)
        say_typing(store, 'x1')
        out = prompt(pay_x, HELPER)
        check('past the ceiling it waits too', not blocked(out) and (deferred(store, tid_x) or [{}])[-1].get('ceiling') is True,
              (out, deferred(store, tid_x)))
        tid_o, pay_o = ready('repo-o', 'o1')
        say_typing(store, 'o1')
        with store.db:
            store.db.execute("UPDATE preferences SET value='2026-01-01T00:00:00+00:00' WHERE key LIKE 'typing:%'")
        check('an old word is not believed (control)', blocked(prompt(pay_o, HELPER)))
        left = store.db.execute("SELECT count(*) FROM preferences WHERE key LIKE 'typing:%'").fetchone()[0]
        check('no word is left behind', left == 0, left)

        print('② without the mod: the pane is read')
        pane['screen'] = screen('the answer I am still')
        tid_s, pay_s = ready('repo-s', 's1', mod=False)
        count = len(typed)
        out = prompt(pay_s, HELPER)
        check('a draft on the screen: the helper message goes through', not blocked(out) and len(typed) == count
              and 'typing' in (deferred(store, tid_s) or [{'reason': ''}])[-1]['reason'], (out, deferred(store, tid_s)))
        end_turn(store, pay_s)
        out = prompt(pay_s, 'The nightly job finished.', source='system')
        check("…and so does a prompt the host marks as not the user's", not blocked(out) and len(typed) == count
              and len([row for row in deferred(store, tid_s) if 'typing' in row['reason']]) == 2, (out, deferred(store, tid_s)))
        end_turn(store, pay_s)
        pane['screen'] = screen()
        count = len(typed)
        out = prompt(pay_s, HELPER)
        steps = typed[-1][1] if len(typed) > count else []
        check('an empty input: handed off, and no ctrl+u for it', blocked(out) and steps and 'clear' not in [k for k, _ in steps], steps)
        tid_u, pay_u = ready('repo-u', 'u1', mod=False)
        prompt(pay_u, 'Add CSV export for the report')
        check("the user's own request, which comes back into the input, is still erased (control)",
              ('clear', typist.clear_presses('Add CSV export for the report')) in typed[-1][1], typed[-1][1])

        print('③ the typist looks again before it types')

        def play(steps, shown, terminal=TMUX):
            keys = []
            try:
                typist.run(terminal, steps, runner=lambda argv: keys.append(argv) or 0, sleep=lambda s: None,
                           adopted=lambda: True,        # ctrl+u, or /clear, leaves the input empty
                           screen=lambda where: screen() if any(k[-1] in ('Enter', 'enter', 'C-u', 'ctrl+u') for k in keys) else shown)
                return keys, None
            except RuntimeError as error:
                return keys, str(error)
        theirs = typist.handoff_steps('claude', 0, request='') if FREE else typist.handoff_steps('claude', typist.clear_presses(HELPER))
        for terminal in (TMUX, CMUX):
            keys, error = play(theirs, screen('just began'), terminal)
            check('typing began after the block (%s): no key is pressed' % terminal['kind'], not keys and 'typing' in (error or ''), (keys[:3], error))
        keys, error = play(theirs, screen())
        check('an empty input: /clear and the carry line are typed (control)', not error
              and [k[-1] for k in keys[-4:]] == ['/clear', 'Enter', typist.CARRY_LINE, 'Enter'], (keys, error))
        ask = 'Add CSV export for the report'
        mine = (typist.handoff_steps('claude', typist.clear_presses(ask), request=ask) if FREE
                else typist.handoff_steps('claude', typist.clear_presses(ask)))
        for shown in (ask + ' and the totals', 'and the totals\n  ' + ask):
            keys, error = play(mine, screen(shown))
            check('more was typed beside the returned request: no key is pressed', not keys and 'typing' in (error or ''), (keys[:3], error))
        keys, error = play(mine, screen('Add CSV export for\n  the report'))
        check('the returned request alone, on wrapped rows, is erased (control)', not error and len(keys) > 4, error)
        keys, error = play(mine, 'export for the\n  report\n' + RULE + '\n  manual mode on\n')
        check('its top has scrolled out of the pane: what stands above is not seen, no key is pressed', not keys and error, (keys[:3], error))
        keys, error = play(mine, '')
        check('the pane cannot be read: no ctrl+u either', not keys and error, (keys[:3], error))
        lines = '\n'.join('line %d' % i for i in range(32))
        marked = '<pasted_content id="1f2e">\n%s\n</pasted_content id="1f2e">' % lines
        for name, sent in (('marked (2.1.355)', 'Read this ' + marked), ('unmarked', 'Read this ' + lines)):
            pasted = (typist.handoff_steps('claude', 4, request=sent) if FREE else typist.handoff_steps('claude', 4))
            keys, error = play(pasted, screen('Read this [Pasted text #1 +31 lines]'))
            check('a paste that came back as its chip is erased, %s (control)' % name, not error and len(keys) > 4, error)
            for shown in ('Read this [Pasted text #1 +31 lines] my new draft', 'my new draft Read this [Pasted text #1 +31 lines]',
                          'Read this [Pasted text #1 +31 lines] [Pasted text #2 +4 lines]', '[Pasted text #2 +4 lines]',
                          '[Pasted text #1 +31 lines] my new draft'):
                keys, error = play(pasted, screen(shown))
                check('%s, %s: no key is pressed' % (shown, name), not keys and error, (keys[:3], error))
        keys, error = play(mine, screen('[Pasted text #1 +31 lines] my new draft'))
        check('a chip beside a draft after a plain request: no key is pressed', not keys and error, (keys[:3], error))
        keys = []
        try:                                             # they type while ctrl+u is being pressed
            typist.run(TMUX, mine, runner=lambda argv: keys.append(argv) or 0, sleep=lambda s: None, adopted=lambda: True,
                       clock=iter(range(0, 10 ** 6)).__next__, screen=lambda where: screen('and also') if keys else screen(ask))
        except RuntimeError:
            pass
        check('words typed while the request is being erased: /clear is not typed onto them', '/clear' not in [k[-1] for k in keys], keys[-3:])
        long = '\n'.join('point %d of the request' % i for i in range(12))
        both = ['/clear', typist.CARRY_LINE]
        for terminal, (name, sent, rows), late in itertools.product((TMUX, CMUX) if FREE else (), (
                ('a short request', 'add csv', ['add csv']), ('a request of 12 lines', long, long.split('\n')),
                ('32 pasted lines, one chip', 'Read this ' + marked, ['Read this [Pasted text #1 +31 lines]'])), (False, True)):
            what = '%s, %s%s' % (name, terminal['kind'], ', a slow screen' if late else '')
            box = Box(terminal, rows, late=late)
            error = box.play(terminal, sent)
            erasing = box.keys.count('ctrl+u')
            check('%s: erased in as few writes as it takes, then both lines are sent (control)' % what, not error and box.sent == both
                  and erasing == (1 + (2 * len(rows) - 1) // 20) * (2 if terminal is CMUX else 1) and box.rows == [''], (error, erasing, box.sent))
            lost = []
            for after in range(1, erasing + 1):
                for draft in ('NEWDRAFT', sent[:3]):              # also words that read like the request
                    box = Box(terminal, rows, draft, after, late)
                    error = box.play(terminal, sent)
                    if not error or box.sent or not box.rows[-1].endswith(draft):
                        lost.append((after, draft, error, box.rows[-1:], box.sent))
            check('%s: words typed after any of the %d writes of ctrl+u stay in the input, nothing is sent' % (what, erasing), not lost,
                  (len(lost), lost[:2]))
            box = Box(terminal, rows, 'NEWDRAFT', erasing + 1, late)
            error = box.play(terminal, sent)
            check('%s: words typed onto /clear: Enter is not pressed' % what, error and not box.sent and 'NEWDRAFT' in box.rows[0], (error, box.sent))
            box = Box(terminal, rows, 'NEWDRAFT', erasing + 3, late)
            error = box.play(terminal, sent)
            check('%s: words typed onto the carry line: Enter is not pressed' % what, error and box.sent == both[:1] and 'NEWDRAFT' in box.rows[0],
                  (error, box.sent))
        if FREE:
            check('a busy screen shows its draft too; an empty box, its example and an unreadable pane are free',
                  not typist.input_free(TMUX, lambda w: screen('mine') + 'esc to interrupt') and typist.input_free(TMUX, lambda w: screen())
                  and typist.input_free(TMUX, lambda w: screen('Try "fix the tests"')) and typist.input_free(TMUX, lambda w: ''))
            check('a dialog in place of the input is not free', not typist.input_free(TMUX, lambda w: 'Do you trust this folder?'))
            check("a transcript line that begins like the input is not taken for it", wake.input_text('❯ old request\nanswer\n' + screen('x')) == 'x')

        print('④ the mod')
        claude = shutil.which('claude')
        if claude:
            done = subprocess.run([claude, 'plugin', 'test', str(ROOT / 'claude-mod')], capture_output=True, text=True, timeout=120)
            check('claude plugin test claude-mod', done.returncode == 0 and ' 0 fail' in done.stdout + done.stderr, (done.stdout + done.stderr)[-400:])
        else:
            print('  skip Claude Code is not installed')
    finally:
        store.db.close()
        shutil.rmtree(base, ignore_errors=True)
    print('%s — %d failed' % ('FAIL' if FAILED else 'PASS · all checks passed', len(FAILED)))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
