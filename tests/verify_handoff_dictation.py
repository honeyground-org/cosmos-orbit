#!/usr/bin/env python3
"""Model-free check that an automatic handoff waits while the user is speaking, and takes a draft left alone along.

Why (measured in Claude Code 2.1.355, 2026-12-23, dictating into a real pane): the input is empty while the voice key is
being held in and for a second or two after the words begin, so a look at the input alone says "nobody is typing"; and a
request a hook blocks, or anything a mod writes into the input, ends the dictation, so the words after it are lost.
/clear leaves both the draft and the dictation as they are. Replayed with the rows those screens showed:

  ① the screen's own signs of speech, and only at the input box
  ② no prompt is blocked to hand off while the user speaks, their own request included (control: silence hands off)
  ③ the supervisor and the typist wait too; Orbit's own listening counts for a turn, not for an open conversation
  ④ a draft left alone: the mod asks, the same checks hold as for the supervisor, and it performs the handoff
  ⑤ another session's message is that agent's words, not the user's

Nothing types into a terminal, opens a microphone or starts a model.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_handoff_retry import CLI, FAILED, check, end_turn, make_repo, shift, state_of, tell, turn  # noqa: E402,F401
from harness import attach, audio, continuity, machine, requirements, supervision, typist, wake  # noqa: E402
from harness.store import Store  # noqa: E402

TMUX = {'kind': 'tmux', 'cli': 'tmux', 'target': '%1'}
RULE = '─' * 100
HELPER = '<agent-message from="helper">The tests pass.</agent-message>'
PEER = '<cross-session-message from="uds:/tmp/x.sock" from-name="other">The tests pass.</cross-session-message>'
NO = object()


def screen(text='', above='', under='  manual mode on · ? for shortcuts'):
    return 'an answer\n%s\n%s\n❯ %s\n%s\n%s\n' % (above, RULE, text, RULE, under)


VOICE = {'the key is held': screen('', ' ' * 88 + 'listening…'),
         'a tap started it': screen('▇', ' ' * 80 + '⏺ REC · tap to send'),
         'the last words are written down': screen('the words so far', ' ' * 86 + 'Transcribing…'),
         'the key is not held long enough yet': screen('', '', '  manual mode on · keep holding…'),
         'a wide pane shows it under the box': screen('▅', '', '  manual mode on · ? for shortcuts' + ' ' * 90 + 'listening…'),
         'under a status line of the user': screen('', '', '  my-project  main\n  manual mode on' + ' ' * 90 + 'Transcribing…')}


def has(module, name):
    return getattr(module, name, NO) is not NO


def reasons(store, tid):
    return [e['payload'].get('reason', '') for e in store.events(tid) if e['kind'] == 'handoff_deferred']


def blocked(reply):
    return (reply or {}).get('decision') == 'block'


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-handoff-dictation-'))
    store = Store(base / 'home')
    typed, pane, mic = [], {'screen': screen(), 'target': '%1'}, {'pids': set()}
    typist.detect = lambda env=None: dict(TMUX, target=pane['target'])
    typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
    typist.read_pane = lambda terminal, where, run=None: pane['screen']
    audio.recording = lambda: mic['pids']
    machine.wake_blocked = lambda home: False
    continuity.set_handoff_mode(store, 'auto')

    def ready(name, session, mod=True):
        pane['target'] = '%' + session                   # a pane of its own, as each session has
        root = make_repo(base, name)
        attach.set_switch(store, 'on', root)
        tid, pay = tell(store, root, base, session)
        wake.note(store, session, 'claude', 'stop', typist.detect())
        if mod:
            continuity.mod_hello(store, session)
        return tid, pay

    def prompt(pay, text):
        return attach.handle(store, 'prompt', dict(pay, prompt=text), 'claude')

    def look(argv):
        return 0, pane['screen']

    def tick(tid, session, **more):
        with store.db:
            store.db.execute("UPDATE terminals SET state='idle', at='2026-01-01T00:00:00+00:00' WHERE session=?", (session,))
        return supervision.tick(store, tid, session, runner=look, sleep=lambda s: None, **more)
    try:
        print('① what the screen says')
        for name, shown in VOICE.items():
            check('%s: someone is speaking' % name, wake.read_state(shown) == 'dictating', wake.read_state(shown))
        check('an empty input is still empty, a draft still a draft (control)',
              wake.read_state(screen()) == 'empty' and wake.read_state(screen('mine')) == 'typing')
        check('a status line that ends with the word is not a sign (control)',
              wake.read_state(screen('', '', '  radio: listening…')) == 'empty')
        for said in ('listening…', '⏺ REC · tap to send', 'Transcribing…', 'it says keep holding…'):
            check('an answer that says "%s" is not a sign (control)' % said, wake.read_state(screen('', said)) == 'empty',
                  wake.read_state(screen('', said)))
        check('a turn at work is still busy (control)', wake.read_state(screen('', ' ' * 88 + 'listening…', '  esc to interrupt')) == 'busy')

        print('② while the user speaks no prompt is blocked')
        for i, (name, text) in enumerate((('a helper message', HELPER), ("the user's own request", 'Add CSV export for the report'))):
            session = 'v%d' % i
            tid, pay = ready('repo-v%d' % i, session)
            pane['screen'], count = VOICE['the key is held'], len(typed)
            out = prompt(pay, text)
            check('%s goes through: no handoff starts' % name, not blocked(out) and len(typed) == count, out)
            check('…the ledger says why, and the handoff is still ready', 'the user is dictating' in (reasons(store, tid) or [''])[-1]
                  and continuity.handoff_ready(state_of(store, tid)), (reasons(store, tid), state_of(store, tid)))
            end_turn(store, pay)
            pane['screen'] = screen()
            check('…silent again: it hands off (control)', blocked(prompt(pay, text)) and len(typed) == count + 1)
        tid, pay = ready('repo-m', 'm1')
        mic['pids'] = {os.getppid()}
        out = prompt(pay, 'Add CSV export for the report')
        check('the microphone runs for this session: the screen need not say so', not blocked(out), out)
        end_turn(store, pay)
        mic['pids'] = {1}
        check('a call in another app holds nothing back (control)', blocked(prompt(pay, 'Add CSV export for the report')))
        mic['pids'] = set()
        if has(audio, 'speaking_here'):
            chain = {30: 20, 20: 10, 10: 1}
            check('the microphone of any process above, and of no other', audio.speaking_here(30, lambda: {10}, chain)
                  and not audio.speaking_here(30, lambda: {11}, chain) and not audio.speaking_here(30, lambda: None, chain)
                  and not audio.speaking_here(5, lambda: {9}, {5: 6, 6: 5}))

        print('③ the supervisor, the typist, and Orbit listening itself')
        tid_s, pay_s = ready('repo-s', 's1', mod=False)
        with store.lock('task:' + tid_s):                # the answer of that stop has been read
            task = store.get(tid_s)
            task['data'].setdefault('supervision', {}).setdefault('s1', {}).pop('sent_for', None)
            store.save(task, task['status'], 'test_setup', {})
        supervision.reading_seconds = lambda chars: 0
        for name, shown in VOICE.items():
            pane['screen'], count = shown, len(typed)
            check('the supervisor waits: %s' % name, tick(tid_s, 's1') == 'dictating' and len(typed) == count)
        keys = []

        def play(steps, shown):
            del keys[:]
            try:
                typist.run(TMUX, steps, runner=lambda argv: keys.append(argv) or 0, sleep=lambda s: None, adopted=lambda: True,
                           screen=lambda where: shown(len(keys)))
            except RuntimeError as error:
                return str(error)
        steps = typist.handoff_steps('claude', 0, request='') if has(typist, 'input_free') else typist.handoff_steps('claude', 0)
        error = play(steps, lambda n: VOICE['the key is held'])
        check('the typist presses nothing', not keys and 'speaking' in (error or ''), (keys, error))
        error = play(steps, lambda n: screen() if n < 2 else screen('and also'))
        check('…and types no carry line onto what the user began in the fresh session', len(keys) == 2 and 'typing' in (error or ''), (keys, error))
        error = play(steps, lambda n: screen())
        check('an empty input: both lines are typed (control)', len(keys) == 4 and not error, (keys, error))
        folder = store.home / 'voice'
        folder.mkdir(exist_ok=True)
        marker = folder / ('listen.%d.rec' % os.getpid())
        pane['screen'] = screen()
        if has(continuity, 'dictating'):
            marker.write_text('hold')
            check('Orbit is listening for one turn: it waits', continuity.dictating(store, TMUX) == 'listen')
            marker.write_text('continuous')
            check('a conversation left open does not hold every handoff (control)', continuity.dictating(store, TMUX) is None)
            marker.unlink()
        words = folder / ('listen.%d.words' % os.getpid())
        for how in ('hold', 'listen', 'walkie'):
            for file, name in ((marker, 'records'), (words, 'writes the words down')):
                file.write_text(how)
                count = len(typed)
                check('Orbit %s (%s), the input is empty: the supervisor starts nothing' % (name, how),
                      tick(tid_s, 's1') == 'dictating' and len(typed) == count and state_of(store, tid_s).get('state') == 'told',
                      state_of(store, tid_s))
                file.unlink()
        marker.write_text('hold')
        seen = {}
        real_run = typist.run

        def spoken_run(terminal, steps, **given):
            seen['spoken'] = given.get('spoken')
            return play_with(steps, given.get('spoken'))

        def play_with(plan, spoken, clock=None):
            del keys[:]
            try:
                real_run(TMUX, plan, runner=lambda argv: keys.append(argv) or 0, sleep=lambda s: None, adopted=lambda: True,
                         clock=clock or iter(range(0, 10 ** 6)).__next__, screen=lambda where: screen(), **({'spoken': spoken} if spoken else {}))
            except (RuntimeError, TypeError) as error:   # TypeError: the old typist could not be told
                return str(error)
        typist.run = spoken_run
        try:
            typist._main({'terminal': TMUX, 'steps': steps, 'home': str(store.home), 'task': tid_s})
        finally:
            typist.run = real_run
        check('the typist asks the same before /clear: nothing is typed', not keys, keys)
        turns = iter([False, True, True, False, False, False])
        error = play_with(steps, lambda: next(turns, False))
        check('a turn spoken after /clear is waited out, then the carry line is typed', len(keys) == 4 and not error, (keys, error))
        turns = iter([False])
        error = play_with(steps, lambda: next(turns, True))
        check('…and one that does not end: no carry line', len(keys) == 2 and error, (keys, error))
        codex = typist.handoff_steps('codex', expect=None)
        error = play_with(codex, lambda: True)
        check('Codex: no /new while Orbit listens', not keys and error, (keys, error))
        turns, told = iter([True, True, False, False]), []
        real_run(TMUX, codex[2:], runner=lambda argv: 0, sleep=lambda s: None, adopted=lambda: True,
                 clock=iter(range(0, 10 ** 6)).__next__, spoken=lambda: told.append(1) or next(turns, False),
                 deliver=lambda terminal, wait, line: ('woken', [str(len(told))])) if has(continuity, 'spoken_turn') else None
        check('…and its carry line waits the turn out', len(told) == 4, told)
        marker.unlink()
        count = len(typed)
        check('Orbit is done listening: the supervisor hands off (control)', tick(tid_s, 's1') == 'handed_off' and len(typed) == count + 1)

        print('④ a draft left alone')

        def still(session):
            if not has(supervision, 'hand_off_with_draft'):
                return None, 'the old code cannot'
            with store.db:
                store.db.execute("UPDATE terminals SET state='idle', at='2026-01-01T00:00:00+00:00' WHERE session=?", (session,))
            return supervision.hand_off_with_draft(store, session, look)
        tid_d, pay_d = ready('repo-d', 'd1')
        pane['screen'], count = screen('half an answer'), len(typed)
        check('the supervisor alone never moves it (control)', tick(tid_d, 'd1') == 'typing' and len(typed) == count)
        pane['screen'] = VOICE['the last words are written down']
        check('spoken into again: it waits', still('d1')[1] == 'dictating' and len(typed) == count, still('d1'))
        pane['screen'] = screen('half an answer')
        marker.write_text('hold')
        held = still('d1')
        check('Orbit listens to a turn: it waits too', held[1] == 'dictating' and len(typed) == count, held)
        marker.unlink()
        done, why = still('d1')
        state = state_of(store, tid_d)
        check('the handoff starts, and the mod has it', done == tid_d and state.get('state') == 'auto' and state.get('claimed_by') == 'mod', (why, state))
        plan = [kind for kind, _ in typed[-1][1]] if len(typed) > count else []
        check('the typist only watches: no ctrl+u, the mod step first', 'mod_grace' in plan and 'clear' not in plan, plan)
        check('the work is carried, the draft is not taken for a request',
              'half an answer' not in json.dumps(store.get(tid_d)['data'].get('carried_prompt') or {}), store.get(tid_d)['data'].get('carried_prompt'))
        check('asked again it does not start twice', still('d1')[0] is None and len(typed) == count + 1)
        tid_n, pay_n = ready('repo-n', 'n1', mod=False)
        check('without the mod nothing could move it: it waits (control)', still('n1')[0] is None)
        tid_q, pay_q = ready('repo-q', 'q1')
        attach.handle(store, 'stop', dict(pay_q, stop_hook_active=False, last_assistant_message='Shall I add the CSV export too?'), 'claude')
        check('the answer asked the user something: their draft may be the reply, so it stays (control)', still('q1')[0] is None, still('q1'))
        out = subprocess.run(CLI + ['--home', str(store.home), 'handoff-claim', '--session', 'nobody', '--still'], capture_output=True, text=True, timeout=60)
        check('the command says no with its reason, exit 1', out.returncode == 1 and '"claimed": false' in out.stdout, out.stdout + out.stderr)
        out = subprocess.run(CLI + ['--home', str(store.home), 'handoff-claim', '--session', 'd1', '--hello'], capture_output=True, text=True, timeout=60)
        named = json.loads(out.stdout or '{}').get('drafts') if out.returncode == 0 else None
        check('the mod is told where a draft is kept: a folder only the user can open',
              bool(named) and Path(named).parent == store.home and Path(named).stat().st_mode & 0o77 == 0, out.stdout + out.stderr)
        if named:
            for i in range(25):
                (Path(named) / ('s-%02d.txt' % i)).write_text('x')
                os.utime(Path(named) / ('s-%02d.txt' % i), (1000 + i, 1000 + i))
            continuity.drafts_folder(store)
            left = sorted(path.name for path in Path(named).glob('*.txt'))
            check('the newest twenty are kept', len(left) == 20 and left[0] == 's-05.txt', left)

        print('⑤ who said it')
        check("another session's message is an agent's", requirements.classify(PEER) == 'agent', requirements.classify(PEER))
        check("…also with the host's line above it", requirements.classify('Another Claude session sent a message:\n' + PEER) == 'agent')
        check('a request that mentions one is the user\'s (control)', requirements.classify('Add a <cross-session-message> parser') == 'requirement')
    finally:
        store.db.close()
        shutil.rmtree(base, ignore_errors=True)
    print('\n%s' % ('FAILED: %d' % len(FAILED) if FAILED else 'all passed'))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
