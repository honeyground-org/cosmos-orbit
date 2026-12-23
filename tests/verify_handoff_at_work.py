#!/usr/bin/env python3
"""Model-free check that no handoff starts in, or is cut off by, a turn that no prompt hook announced.

Why (measured 2026-12-22 and 23, seven failed handoffs in 48 hours, "the fresh session did not take the task over within 25s"):
a teammate's message, and at times a background task's notification, starts a turn in Claude Code without a prompt hook,
so Orbit took the session for idle. In four the user's message was typed into such a turn and held for a handoff whose /clear
waited behind it (one reached the session 90 seconds late); in three a waiting notification started a turn 20 to 90 ms
after the message was blocked. Replayed with synthetic data:

  ① the transcript tells a running turn from a stopped one
  ② a message typed into such a turn goes through, and the handoff waits (control: the turn ended, handed off)
  ③ a notification that arrives while a handoff is under way is carried along, whole
  ④ the typist does not type /clear into a working session; the request that came back into the input is sent there
  ⑤ what a handoff that never began held goes back to the session at work (live 2026-12-23: a teammate's message starts
     its turn past the mod too, and the held request had no answer in two minutes)
  (the mod's side: claude plugin test claude-mod, run by verify_handoff_typing.py)

Nothing types into a terminal or starts a model: the store is a temporary folder, the terminal and typist are fakes.
"""
import datetime
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_handoff_retry import CLI, FAILED, check, make_repo, state_of, tell  # noqa: E402
from harness import attach, continuity, typist  # noqa: E402
from harness.store import Store  # noqa: E402

at_work = getattr(continuity, 'turn_at_work', lambda path=None, since=None, lines=None: False)
TMUX = {'kind': 'tmux', 'cli': 'tmux', 'target': '%1'}
NOTICE = '<task-notification>\n<status>completed</status>\n</task-notification>'
MATE = 'Another Claude session sent a message:\n<teammate-message teammate_id="tests">All pass.</teammate-message>'
RULE = '─' * 60


def stamp(seconds=0):
    at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
    return at.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def row(kind, content=None, seconds=1, **more):
    message = {} if content is None else {'message': {'role': kind, 'content': content}}
    return json.dumps(dict({'type': kind, 'timestamp': stamp(seconds)}, **message, **more), separators=(',', ':'))


SAID = row('assistant', [{'type': 'text', 'text': 'Reading it.'}])
ENDED = row('system', subtype='stop_hook_summary')
RESULT = row('user', [{'type': 'tool_result', 'tool_use_id': 't', 'content': 'ok'}])


def screen(text='', foot='auto mode on'):
    return 'an answer\n%s\n❯ %s\n%s\n  %s\n' % (RULE, text, RULE, foot)


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-at-work-'))
    store = Store(base / 'home')
    typed = []
    typist.detect = lambda env=None: TMUX
    typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append(steps)
    typist.read_pane = lambda terminal, where, run=None: screen()
    continuity.set_handoff_mode(store, 'auto')
    try:
        print('① the transcript')
        for name, lines, expected in (
                ('a notification after the last stop', [SAID, ENDED, row('user', NOTICE)], True),
                ('a teammate message, and the answer to it', [SAID, ENDED, row('user', MATE), SAID], True),
                ('a tool at work', [ENDED, SAID, RESULT], True),
                ('sent back by a Stop hook', [SAID, ENDED, row('user', 'Stop hook feedback:\nnot yet', isMeta=True)], True),
                ('stopped (control)', [row('user', NOTICE), SAID, ENDED], False),
                ('stopped, then a blocked prompt and /model at the idle input (control)',
                 [SAID, ENDED, row('system', subtype='informational'), row('user', '<command-name>/model</command-name>'),
                  row('user', '<local-command-stdout>ok</local-command-stdout>')], False),
                ('interrupted by the user (control)', [ENDED, SAID, row('user', [{'type': 'text', 'text': '[Request interrupted by user]'}])], False),
                ('ended by an API error (control)', [ENDED, row('assistant', [], isApiErrorMessage=True)], False),
                ('compacted at the idle input (control)', [SAID, ENDED, row('system', subtype='compact_boundary'),
                                                           row('user', 'Summary of the conversation', isCompactSummary=True)], False),
                ("a subagent's own row (control)", [SAID, ENDED, row('assistant', [], isSidechain=True)], False),
                ('no row says (control)', ['{"type":"mode"}', 'not json'], False)):
            check(name, at_work(lines=lines) is expected, at_work(lines=lines))
        check("rows of the turn that stopped, its summary not written yet (control)", at_work(since=stamp(5).replace('Z', '+00:00'), lines=[SAID]) is False)
        check('a transcript that cannot be read says nothing (control)', at_work(str(base / 'none')) is False)

        print('② a message typed into such a turn')

        def ready(name, session, rows):
            root = make_repo(base, name)
            attach.set_switch(store, 'on', root)
            tid, pay = tell(store, root, base, session)
            continuity.mod_hello(store, session)
            with open(pay['transcript_path'], 'a', encoding='utf-8') as stream:
                stream.write('\n'.join(rows) + '\n')
            return tid, pay

        def prompt(pay, text):
            return attach.handle(store, 'prompt', dict(pay, prompt=text), 'claude')

        def blocked(reply):
            return (reply or {}).get('decision') == 'block'

        def deferred(tid):
            return [e['payload']['reason'] for e in store.events(tid) if e['kind'] == 'handoff_deferred']
        for n, (name, rows) in enumerate((('a notification', [row('user', NOTICE), SAID]), ('a teammate message', [row('user', MATE)]))):
            tid, pay = ready('repo-w%d' % n, 'w%d' % n, rows)
            out = prompt(pay, 'Never let #70 break production')
            check('%s started the turn: the message goes through at once' % name, not blocked(out) and not typed, out)
            check('…the handoff waits, and the ledger says why', deferred(tid) and 'during a turn' in deferred(tid)[-1]
                  and continuity.handoff_ready(state_of(store, tid)), (deferred(tid), state_of(store, tid)))
        tid, pay = ready('repo-e', 'e1', [row('user', NOTICE), SAID, ENDED])
        check('that turn has ended: the message hands off (control)', blocked(prompt(pay, 'Never let #70 break production'))
              and state_of(store, tid).get('state') == 'auto', state_of(store, tid))
        tid_n, pay_n = ready('repo-n', 'n1', [])
        check('no such turn: the message hands off (control)', blocked(prompt(pay_n, 'Add CSV export')))

        print('③ a notification while the handoff is under way')

        def inflight(session, text):
            done = subprocess.run(CLI + ['--home', str(store.home), 'handoff-claim', '--session', session, '--inflight', text],
                                  capture_output=True, text=True, timeout=60)
            return done.returncode == 0 and json.loads(done.stdout or '{}').get('carried') is True
        out = prompt(pay_n, NOTICE)
        check('one whose prompt hook runs is blocked and carried (no mod needed)', blocked(out) and 'under way' in out['reason']
              and NOTICE in store.get(tid_n)['data']['carried_prompt']['text'], out)
        tid_z, pay_z = ready('repo-z', 'z1', [])
        check('…with no handoff under way it goes through and nothing is carried (control)', not blocked(prompt(pay_z, NOTICE))
              and not store.get(tid_z)['data'].get('carried_prompt'), store.get(tid_z)['data'].get('carried_prompt'))
        check('it is carried with the request', inflight('n1', NOTICE))
        carried = store.get(tid_n)['data']['carried_prompt']['text']
        check('…both are there', carried.startswith('Add CSV export') and NOTICE in carried, carried)
        report = 'finding %d\n' * 900 % tuple(range(900)) + 'LAST LINE'
        check('a long report is carried too', inflight('n1', report))
        carried = store.get(tid_n)['data']['carried_prompt']['text']
        files = list((store.home / 'runs' / tid_n).glob('inflight-*.txt'))
        check('…its beginning and the path of the whole, which only the user can read', 'finding 0' in carried and len(carried) <= 4400 and files
              and str(files[0]) in carried and files[0].read_text(encoding='utf-8') == report and files[0].stat().st_mode & 0o77 == 0,
              (len(carried), files))
        check('no handoff under way: nothing is carried, the message goes its way (control)', not inflight('w0', NOTICE) and not inflight('nobody', NOTICE))

        print('④ the typist')

        def play(steps, shows, release=None):
            keys, looks = [], iter(shows)
            more = {'release': release} if release else {}
            last = [None]

            def look(where):
                last[0] = next(looks, last[0]) if not keys else screen()
                return last[0]
            try:
                typist.run(TMUX, steps, runner=lambda argv: keys.append(argv[-1]) or 0, sleep=lambda s: None, adopted=lambda: True, screen=look, **more)
            except RuntimeError as error:
                return keys, str(error)
            return keys, None
        busy = screen('', 'esc to interrupt')
        for name, steps, shown in (('nothing in the input', typist.handoff_steps('claude', 0, request=''), ''),
                                   ('the returned request', typist.handoff_steps('claude', 3, request='add csv'), 'add csv')):
            keys, error = play(steps, [screen(shown, 'esc to interrupt')] * 40)
            check('a turn is running, %s: no key is pressed' % name, not keys and 'turn is running' in (error or ''), (keys, error))
            keys, error = play(steps, [screen(shown, 'esc to interrupt')] * 2 + [screen(shown)] * 9)
            check('busy for a moment only, %s: /clear and the carry line (control)' % name, not error and '/clear' in keys
                  and typist.CARRY_LINE in keys, (keys, error))
        if hasattr(typist, 'Busy'):
            steps, asked = typist.handoff_steps('claude', 3, request='add csv'), []
            keys, error = play(steps, [screen('add csv', 'esc to interrupt')] * 40, lambda: asked.append(1) or True)
            check('Orbit lets go of the request: Enter sends it into that turn, and nothing else is typed',
                  len(keys) == 1 and 'nter' in keys[0] and asked and 'turn is running' in (error or ''), (keys, error))
            keys, error = play(steps, [screen('add csv', 'esc to interrupt')] * 40, lambda: False)
            check('Orbit does not let go: no key (control)', not keys and error, (keys, error))
            keys, error = play(steps, [screen('add csv and more', 'esc to interrupt')] * 40, lambda: asked.append(2) or True)
            check('the user typed on: no key, and Orbit keeps it (control)', not keys and 2 not in asked and error, (keys, error))

        print('⑤ what was held goes back')

        def release(session):
            done = subprocess.run(CLI + ['--home', str(store.home), 'handoff-claim', '--session', session, '--release', 'a turn began'],
                                  capture_output=True, text=True, timeout=60)
            return json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else {}

        def claim(session):
            subprocess.run(CLI + ['--home', str(store.home), 'handoff-claim', '--session', session], capture_output=True, timeout=60)
        tid, pay = ready('repo-r', 'r1', [])
        prompt(pay, 'Add CSV export')
        first = state_of(store, tid).get('auto_at')
        check('the mod did not take the handoff: nothing is let go (control)', not release('r1') and state_of(store, tid).get('state') == 'auto')
        claim('r1')
        held = release('r1')
        check("the user's request comes back as their own words", held.get('text') == 'Add CSV export' and held.get('as_user') is True, held)
        check('…the handoff waits for the next occasion, no attempt counted, and the ledger says why', state_of(store, tid).get('state') == 'checkpointed'
              and deferred(tid)[-1:] == ['a turn began'] and not [e for e in store.events(tid) if e['kind'] == 'handoff_auto_failed'],
              state_of(store, tid))
        check('…and it is given once', not release('r1'))
        out = prompt(pay, 'Then the PDF')
        text = store.get(tid)['data']['carried_prompt']['text']
        check('the next request hands off, without the one already given back', blocked(out) and 'PDF' in text and 'CSV' not in text, (out, text))
        if first:
            try:
                continuity.auto_failed(store, tid, 'the first typist gave up late', at=first)
            except TypeError:
                pass
        check("the first attempt's typist, late, does not end the second", state_of(store, tid).get('state') == 'auto', state_of(store, tid))
        claim('r1')
        inflight('r1', NOTICE)
        held = release('r1')
        check('joined by a notification, both come back, not as the words of the user', held.get('as_user') is False and 'PDF' in (held.get('text') or '')
              and NOTICE in held['text'] and held['text'].startswith('[orbit]'), held)
        long = 'row %d\n' * 900 % tuple(range(900)) + 'LAST LINE'
        prompt(pay, long)
        text = store.get(tid)['data']['carried_prompt']['text']
        kept = [f for f in (store.home / 'runs' / tid).glob('inflight-*.txt') if str(f) in text]
        check('a request longer than a carried one may be names the file that holds it whole', kept and kept[0].read_text(encoding='utf-8').rstrip() == long, text[-200:])
    finally:
        store.db.close()
        shutil.rmtree(base, ignore_errors=True)
    print('%s — %d failed' % ('FAIL' if FAILED else 'PASS · all checks passed', len(FAILED)))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
