#!/usr/bin/env python3
"""Model-free check of how a handoff ends: by the user, by a compaction, by expiry, or by Orbit typing it.

Two observed failures are replayed with synthetic data:
  - a session told to hand off kept working, its host compacted it twice, and 18 hours later an unrelated new
    session in the same folder took its task over (the open handoff never closed and never expired);
  - the control: /clear 13 minutes after the message hands the task over, as it should.
Auto mode is checked with a fake terminal: nothing is typed into a real one, except in section ⑥, which types
into a throwaway tmux session when tmux is installed. Every rule has a control.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
for name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_HANDOFF_AT', 'ORBIT_HANDOFF_MIN_GROWTH', 'TMUX', 'TMUX_PANE', 'CMUX_PANEL_ID'):
    os.environ.pop(name, None)  # never type into the terminal running this check

for _marker in ('CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID'):  # these runs stand for sessions a person opened,
    os.environ.pop(_marker, None)                                    # not ones an agent delegated (attach.delegated)
from harness import attach, continuity, requirements, supervision, typist, wake  # noqa: E402
from harness.store import Store, now  # noqa: E402

FAILED = []


def check(name, condition, detail=''):
    print(('  ok  ' if condition else '  FAIL') + ' ' + name + ((' — ' + str(detail)[:300]) if detail and not condition else ''))
    if not condition:
        FAILED.append(name)


def make_repo(base, name):
    root = base / name
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    (root / 'app.py').write_text('print("hello")\n')
    subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', '-C', str(root), 'add', '.'], check=True)
    subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', '-C', str(root), 'commit', '-q', '-m', 'f'], check=True)
    return root


def turn(path, tokens):
    row = {'type': 'assistant', 'message': {'id': 'm%d' % tokens, 'model': 'claude-test',
                                             'usage': {'input_tokens': 5, 'cache_creation_input_tokens': 995,
                                                       'cache_read_input_tokens': tokens - 1000}}}
    with open(path, 'a') as stream:
        stream.write(json.dumps(row) + '\n')


def kinds(store, tid):
    return [row['kind'] for row in store.events(tid)]


def tell(store, root, base, session, tokens=210_000):
    """Drive one session to 'told': past the point, asked once, checkpointed, told."""
    path = base / (session + '.jsonl')
    turn(path, 50_000)
    pay = {'cwd': str(root), 'session_id': session, 'transcript_path': str(path)}
    attach.handle(store, 'session-start', dict(pay, source='startup'), 'claude')
    attach.handle(store, 'prompt', dict(pay, prompt='Refactor app.py into a module with tests and keep the output identical'), 'claude')
    tid = attach.current_task(store, root)['id']
    turn(path, tokens)
    attach.handle(store, 'prompt', dict(pay, prompt='keep going with the remaining tests'), 'claude')
    attach.handle(store, 'stop', dict(pay, stop_hook_active=False, last_assistant_message='Half done.'), 'claude')
    continuity.record_checkpoint(store, tid, 'Write tests/test_mod.py', notes='mod.py extracted')
    told = attach.handle(store, 'stop', dict(pay, stop_hook_active=True, last_assistant_message='checkpoint saved'), 'claude')
    return tid, pay, path, told


def end_turn(store, pay):
    """Stops until the Stop hook lets the turn end (it may send it back first). Returns how often it did."""
    blocked = 0
    while blocked < 6:
        reply = attach.handle(store, 'stop', dict(pay, stop_hook_active=blocked > 0, last_assistant_message='Answered.'), 'claude')
        if (reply or {}).get('decision') != 'block':
            return blocked
        blocked += 1
    raise AssertionError('the Stop hook never let the turn end')


def age(store, tid, seconds):
    """Move the handoff's times back, as if it was told `seconds` ago."""
    from datetime import datetime, timedelta, timezone
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    with store.lock('task:' + tid):
        task = store.get(tid)
        state = task['data']['handoff_state']
        for key in ('at', 'checkpoint_at', 'told_at'):
            state[key] = stamp
        store.save(task, task['status'], 'test_setup', {})


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-verify-handoff-'))
    store = Store(base / 'home')
    continuity.set_threshold(store, '200k', global_default=True)  # the scenarios below drive sessions past 200k

    print('① a compaction closes the open handoff, and the session is measured again from there')
    root = make_repo(base, 'repo-compact')
    attach.set_switch(store, 'on', root)
    tid, pay, path, told = tell(store, root, base, 'a1')
    check('told: the message says Orbit cannot clear the session itself, and names /clear and /new',
          told and 'cannot clear this session itself' in told.get('systemMessage', '') and '/clear' in told['systemMessage']
          and '/new' in told['systemMessage'], told)
    check('the told time is recorded', bool(store.get(tid)['data']['handoff_state'].get('told_at')))
    turn(path, 32_000)  # the host compacted the session: 210k -> 32k, same session id
    attach.handle(store, 'prompt', dict(pay, prompt='how far did the tests get?'), 'claude')
    state = store.get(tid)['data']['handoff_state']
    check('compaction observed → the handoff is closed (state compacted)', state.get('state') == 'compacted', state)
    other = attach.handle(store, 'session-start', {'cwd': str(root), 'session_id': 'a2', 'source': 'startup'}, 'claude')
    check('an unrelated new session in the same folder does not take the task (the observed defect)',
          (store.session_task('a2') or {}).get('task_id') != tid and '[orbit] task' not in str(other), store.session_task('a2'))
    turn(path, 150_000)
    attach.handle(store, 'prompt', dict(pay, prompt='keep going with the remaining tests'), 'claude')
    check('…below the point again after compaction: silent', store.get(tid)['data']['handoff_state']['state'] == 'compacted')
    turn(path, 215_000)
    out = attach.handle(store, 'prompt', dict(pay, prompt='keep going with the remaining tests'), 'claude')
    brief = out['hookSpecificOutput']['additionalContext'] if out else ''
    check('…past the point again: recommended again in the same session (re-armed)',
          store.get(tid)['data']['handoff_state']['state'] == 'recommended' and 'CONTEXT 215k' in brief, brief[-300:])
    check('two recommendations in the ledger', kinds(store, tid).count('handoff_recommended') == 2)

    # the PreCompact hook closes it too, before any measurement shows the drop
    root_b = make_repo(base, 'repo-precompact')
    attach.set_switch(store, 'on', root_b)
    tid_b, pay_b, _, _ = tell(store, root_b, base, 'b1')
    attach.handle(store, 'pre-compact', dict(pay_b, trigger='auto'), 'claude')
    check('PreCompact closes the open handoff as well', store.get(tid_b)['data']['handoff_state']['state'] == 'compacted')

    print('② an open handoff expires; a prompt /clear still hands over (control)')
    root_c = make_repo(base, 'repo-expiry')
    attach.set_switch(store, 'on', root_c)
    tid_c, pay_c, _, _ = tell(store, root_c, base, 'c1')
    age(store, tid_c, 13 * 60)
    attach.handle(store, 'session-start', {'cwd': str(root_c), 'session_id': 'c2', 'source': 'clear'}, 'claude')
    check('13 minutes after the message, /clear hands the task over (control)',
          (store.session_task('c2') or {}).get('task_id') == tid_c and store.get(tid_c)['data']['handoff_state']['state'] == 'adopted')
    root_d = make_repo(base, 'repo-expired')
    attach.set_switch(store, 'on', root_d)
    tid_d, pay_d, _, _ = tell(store, root_d, base, 'd1')
    age(store, tid_d, 13 * 3600)
    attach.handle(store, 'session-start', {'cwd': str(root_d), 'session_id': 'd2', 'source': 'startup'}, 'claude')
    check('13 hours later, with the old session still open, a new session does not take it',
          (store.session_task('d2') or {}).get('task_id') != tid_d, store.session_task('d2'))
    check('invitation_open: a stampless record from older ledgers stays open (compatibility)',
          continuity.invitation_open({'state': 'told'}) and not continuity.invitation_open({'state': 'compacted'}))

    print('③ auto mode: the next request starts the fresh context by itself (fake terminal)')
    root_e = make_repo(base, 'repo-auto')
    attach.set_switch(store, 'on', root_e)
    typed = []
    real_detect, real_spawn = typist.detect, typist.spawn
    fake = {'kind': 'cmux', 'cli': '/bin/echo', 'target': 'PANEL-1'}
    try:
        typist.detect = lambda env=None: fake
        typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
        check('the handoff mode is auto when nothing is set (2026-12-03: a stop is not left at "type /clear")',
              continuity.handoff_mode(store) == 'auto')
        continuity.set_handoff_mode(store, 'tell')
        tid_e, pay_e, _, told_e = tell(store, root_e, base, 'e1')
        out = attach.handle(store, 'prompt', dict(pay_e, prompt='Also add CSV export for the report'), 'claude')
        check('tell mode (set): the request goes through, nothing typed (control)', out is None or 'decision' not in out)
        check('…and nothing was typed', not typed)
        continuity.set_handoff_mode(store, 'auto')
        root_f = make_repo(base, 'repo-auto-2')
        attach.set_switch(store, 'on', root_f)
        tid_f, pay_f, _, told_f = tell(store, root_f, base, 'f1')
        check('auto mode: the message says the next request hands off by itself',
              told_f and 'starts a fresh context by itself' in told_f.get('systemMessage', ''), told_f)
        question = attach.handle(store, 'prompt', dict(pay_f, prompt='What did the last test print?'), 'claude')
        check('a question is answered in place, not handed off (control)', (question or {}).get('decision') != 'block' and not typed)
        end_turn(store, pay_f)  # the answer ends the turn; the next request arrives at an idle input line
        request = 'Add CSV export for the report\nwith one row per item'
        out = attach.handle(store, 'prompt', dict(pay_f, prompt=request), 'claude')
        check('a request is blocked here and carried over', out and out.get('decision') == 'block' and 'carried over' in out['reason'], out)
        steps_f = typed[-1][1] if typed else []
        keys = [s[1] for s in steps_f if s[0] in ('key', 'text')]
        kinds_f = [s[0] for s in steps_f]
        # The request the host put back has two lines: its text, the line break, the first line's text — three
        # presses, and a margin of two. In cmux only the presses it refuses over that draft are forced (typist.run;
        # verify_routes ⑮ runs it against cmux's rule).
        check('the typist empties the input first (the presses the restored request of two lines takes, and a margin), '
              'then /clear, Enter, the carry line, Enter', ('clear', 5) in steps_f
              and kinds_f.index('clear') < steps_f.index(('text', '/clear'))
              and keys == ['/clear', 'enter', typist.CARRY_LINE, 'enter'], steps_f)
        check('…and the carry line waits until the task was taken over', typed and ('adopted', 25.0) in typed[-1][1]
              and typed[-1][2] == tid_f, typed[-1][1] if typed else None)
        data = store.get(tid_f)['data']
        check('the request is in the ledger (carried_prompt) and the state is auto',
              data['carried_prompt']['text'] == request and data['handoff_state']['state'] == 'auto' and 'handoff_auto' in kinds(store, tid_f))
        typist.detect = lambda env=None: dict(fake, target='PANEL-2')
        attach.handle(store, 'session-start', {'cwd': str(root_f), 'session_id': 'f9', 'source': 'clear'}, 'claude')
        check('a /clear in another pane does not take the auto handoff (observed: another session took it)',
              (store.session_task('f9') or {}).get('task_id') != tid_f and store.get(tid_f)['data']['handoff_state']['state'] == 'auto')
        typist.detect = lambda env=None: fake
        start = attach.handle(store, 'session-start', {'cwd': str(root_f), 'session_id': 'f2', 'source': 'clear'}, 'claude')
        brief = start['hookSpecificOutput']['additionalContext'] if start else ''
        check('the fresh session takes the task over and its brief carries the request',
              (store.session_task('f2') or {}).get('task_id') == tid_f and 'CARRIED OVER' in brief and 'one row per item' in brief, brief[-400:])
        line = attach.handle(store, 'prompt', {'cwd': str(root_f), 'session_id': 'f2', 'prompt': typist.CARRY_LINE}, 'claude')
        check('the typed carry line is not a new requirement', requirements.classify(typist.CARRY_LINE) == 'trivial'
              and not store.get(tid_f)['data'].get('requirements_pending'), line)
        check('…and the carried request reached exactly that session', store.get(tid_f)['data']['carried_prompt'].get('served_to') == 'f2')
        later = continuity.handoff_lines(dict(store.get(tid_f)['data'], context_live={'session': 'f3'}), 'cosmos-orbit', tid_f)
        check('a later session does not receive the carried request again', not any(l.startswith('CARRIED') for l in later), later)
        # 2026-11-05: the session that received the request at 11:01 (and did it) was told to do it 'now' again in
        # its 12:20 brief. The request belongs to the turn the carry line starts, not to every brief after it.
        pay_f2 = {'cwd': str(root_f), 'session_id': 'f2'}
        mine = continuity.handoff_lines(store.get(tid_f)['data'], 'cosmos-orbit', tid_f)
        check('during the turn the carry line started, the request is still in its brief (control)',
              any(l.startswith('CARRIED') for l in mine), mine)
        end_turn(store, pay_f2)
        attach.handle(store, 'prompt', dict(pay_f2, prompt='이어서 진행해'), 'claude')  # the 12:20 go-ahead
        done_f = store.get(tid_f)
        mine = continuity.handoff_lines(done_f['data'], 'cosmos-orbit', tid_f)
        check("the receiving session's next request no longer carries it (the 12:20 brief)",
              not any(l.startswith('CARRIED') for l in mine), mine)
        undone = json.loads(json.dumps(done_f))
        undone['data']['carried_prompt'].pop('consumed_at', None)
        check('…dropping the line alone does not change the digest, so it sends no brief by itself',
              attach.brief_digest(store, done_f) == attach.brief_digest(store, undone)
              and 'consumed_at' in done_f['data']['carried_prompt'], done_f['data']['carried_prompt'])
        attach.handle(store, 'pre-compact', dict(pay_f2, trigger='auto'), 'claude')  # the whole brief goes again
        resent = attach.handle(store, 'prompt', dict(pay_f2, prompt='이어서 진행해'), 'claude')
        resent = (resent or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
        check('…the whole brief sent again after a compaction does not carry it either',
              'GOAL:' in resent and 'CARRIED OVER' not in resent, resent[-400:])
        count = len(typed)
        root_g = make_repo(base, 'repo-codex')
        attach.set_switch(store, 'on', root_g)
        tid_g, pay_g, _, _ = tell(store, root_g, base, 'g1')
        codex = continuity.auto_handoff(store, store.get(tid_g), 'g1', 'Add PDF export', 'requirement', 'codex')
        steps = typed[-1][1] if len(typed) > count else []
        check('Codex: the request is blocked and carried, and the Codex order is typed (measured 0.166: it keeps the '
              'block; no ctrl+u, /new, a fresh conversation, the carry line, the takeover)',
              (codex or {}).get('decision') == 'block' and len(typed) == count + 1
              and [k for k, _ in steps] == ['wait', 'codex_new', 'deliver', 'adopted']
              and store.get(tid_g)['data']['handoff_state']['state'] == 'auto', (codex, steps))
        typist.detect = lambda env=None: None
        root_h = make_repo(base, 'repo-noterm')
        attach.set_switch(store, 'on', root_h)
        tid_h, pay_h, _, told_h = tell(store, root_h, base, 'h1')
        out = attach.handle(store, 'prompt', dict(pay_h, prompt='Add PDF export'), 'claude')
        check('no terminal to type into: the request goes through and the message asks the user (control)',
              (out or {}).get('decision') != 'block' and 'cannot clear this session itself' in (told_h or {}).get('systemMessage', ''), told_h)
    finally:
        typist.detect, typist.spawn = real_detect, real_spawn
        continuity.set_handoff_mode(store, 'tell')

    print('③-a a checkpoint written just before the point is the handoff\'s: the next request hands off (2026-11-05 12:20)')
    # Observed: the session wrote a checkpoint at 12:18 (341k, point 350k); at 12:20 the user's go-ahead crossed the
    # point (355k) and was only "recommended": no handoff, a checkpoint asked for again, and the user had to send
    # another message.
    typed = []
    try:
        typist.detect = lambda env=None: fake
        typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
        continuity.set_handoff_mode(store, 'auto')

        def near_point(name, checkpoint_at, compact_to=None):
            """A session that wrote its checkpoint at `checkpoint_at` tokens, then (optionally) was compacted, then
            crossed the 200k point with a go-ahead. Returns (task id, reply to the go-ahead)."""
            root_ = make_repo(base, name)
            attach.set_switch(store, 'on', root_)
            path_ = base / (name + '.jsonl')
            turn(path_, 50_000)
            pay_ = {'cwd': str(root_), 'session_id': name, 'transcript_path': str(path_)}
            attach.handle(store, 'session-start', dict(pay_, source='startup'), 'claude')
            attach.handle(store, 'prompt', dict(pay_, prompt='Refactor app.py into a module with tests and keep the output identical'), 'claude')
            tid_ = attach.current_task(store, root_)['id']
            turn(path_, checkpoint_at)
            attach.handle(store, 'prompt', dict(pay_, prompt='keep going with the remaining tests'), 'claude')
            continuity.record_checkpoint(store, tid_, 'Write tests/test_mod.py', notes='mod.py extracted')
            end_turn(store, pay_)
            if compact_to:
                turn(path_, compact_to)
                attach.handle(store, 'prompt', dict(pay_, prompt='이어서 진행해'), 'claude')
                end_turn(store, pay_)
            turn(path_, 205_000)
            return tid_, attach.handle(store, 'prompt', dict(pay_, prompt='이어서 진행해'), 'claude')

        count = len(typed)
        tid_r, out = near_point('repo-early-checkpoint', 190_000)
        check('a checkpoint at 95% of the point: the go-ahead that crosses it hands off at once (the 12:20 defect)',
              (out or {}).get('decision') == 'block' and len(typed) == count + 1
              and store.get(tid_r)['data']['handoff_state'].get('state') == 'auto', (out, store.get(tid_r)['data']['handoff_state']))
        count = len(typed)
        tid_r, out = near_point('repo-old-checkpoint', 100_000)
        check('control: a checkpoint at half the point is stale; a fresh one is asked for first',
              (out or {}).get('decision') != 'block' and len(typed) == count
              and store.get(tid_r)['data']['handoff_state'].get('state') == 'recommended', store.get(tid_r)['data']['handoff_state'])
        count = len(typed)
        tid_r, out = near_point('repo-checkpoint-before-compaction', 190_000, compact_to=40_000)
        check('control: a checkpoint from before a compaction describes a context that is gone; a fresh one is asked for',
              (out or {}).get('decision') != 'block' and len(typed) == count
              and store.get(tid_r)['data']['handoff_state'].get('state') == 'recommended', store.get(tid_r)['data']['handoff_state'])
        continuity.set_handoff_mode(store, 'tell')
        count = len(typed)
        tid_r, out = near_point('repo-early-checkpoint-tell', 190_000)
        check('tell mode: nothing is typed, the handoff is ready (checkpointed) and the Stop hook tells the user (control)',
              (out or {}).get('decision') != 'block' and len(typed) == count
              and store.get(tid_r)['data']['handoff_state'].get('state') == 'checkpointed', store.get(tid_r)['data']['handoff_state'])
    finally:
        typist.detect, typist.spawn = real_detect, real_spawn
        continuity.set_handoff_mode(store, 'tell')

    print('③-b a message sent while the session is working never starts the handoff (2026-11-05 10:56)')
    # Observed: a go-ahead started a turn; a request typed while that turn ran was blocked, /clear went into the host's
    # input queue, the typist gave up after 25 s, and the queued /clear ran 4 minutes later when the turn ended.
    typed = []
    try:
        typist.detect = lambda env=None: fake
        typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
        continuity.set_handoff_mode(store, 'auto')
        root_m = make_repo(base, 'repo-midturn')
        attach.set_switch(store, 'on', root_m)
        tid_m, pay_m, _, _ = tell(store, root_m, base, 'm1')
        attach.handle(store, 'prompt', dict(pay_m, prompt='What did the last test print?'), 'claude')  # a turn starts
        mid = attach.handle(store, 'prompt', dict(pay_m, prompt='Keep the flow exact so that no session is ever lost'), 'claude')
        state = store.get(tid_m)['data']['handoff_state']
        check('a request typed during a turn is not blocked and nothing is typed (the incident)',
              (mid or {}).get('decision') != 'block' and not typed and state.get('state') in ('checkpointed', 'told'),
              (mid, typed, state.get('state')))
        check('…the ledger says why the handoff waited', 'handoff_deferred' in kinds(store, tid_m), kinds(store, tid_m)[-6:])
        real_reply = attach._stop_reply
        try:
            attach._stop_reply = lambda *a: {'decision': 'block', 'reason': 'Orbit: a fixed check failed. Fix it now.'}
            attach.handle(store, 'stop', dict(pay_m, stop_hook_active=False, last_assistant_message='Done.'), 'claude')
        finally:
            attach._stop_reply = real_reply
        inside = attach.handle(store, 'prompt', dict(pay_m, prompt='Also add CSV export while you are at it'), 'claude')
        check('a request typed after the Stop hook sent the turn back is still during the turn: not blocked',
              (inside or {}).get('decision') != 'block' and not typed, inside)
        end_turn(store, pay_m)
        after = attach.handle(store, 'prompt', dict(pay_m, prompt='Add PDF export for the report'), 'claude')
        check('after the turn ended, the next request hands off (control)',
              (after or {}).get('decision') == 'block' and len(typed) == 1
              and store.get(tid_m)['data']['handoff_state']['state'] == 'auto', (after, len(typed)))
        attach.handle(store, 'prompt', dict(pay_m, prompt='What did the export write?'), 'claude')  # turn left open
        attach.handle(store, 'session-start', dict(pay_m, source='resume'), 'claude')               # process restarted
        check('a session that restarts (resume) is at its input line: a turn left open is closed',
              not store.get(tid_m)['data']['supervision']['m1'].get('turn_open'))
        # e2e 2026-11-05: the Stop came while the independent review held the task ('Another harness process owns this
        # task'); the turn stayed open, and the next request was taken for one typed during a turn.
        root_l = make_repo(base, 'repo-review-lock')
        attach.set_switch(store, 'on', root_l)
        tid_l, pay_l, _, _ = tell(store, root_l, base, 'rl1')
        attach.handle(store, 'prompt', dict(pay_l, prompt='What did the last test print?'), 'claude')   # a turn starts
        with store.lock('task:' + tid_l):                                                               # the review holds it
            attach.handle(store, 'stop', dict(pay_l, stop_hook_active=True, last_assistant_message='Answered.'), 'claude')
        count = len(typed)
        after_l = attach.handle(store, 'prompt', dict(pay_l, prompt='Add PDF export for the report'), 'claude')
        check('a Stop while the review holds the task still ends the turn: the next request hands off',
              (after_l or {}).get('decision') == 'block' and len(typed) == count + 1
              and 'handoff_deferred' not in kinds(store, tid_l)[-5:], (after_l, kinds(store, tid_l)[-5:]))
        root_rk = make_repo(base, 'repo-review-lock-continued')
        attach.set_switch(store, 'on', root_rk)
        tid_rk, pay_rk, _, _ = tell(store, root_rk, base, 'rk1')
        attach.handle(store, 'prompt', dict(pay_rk, prompt='What did the last test print?'), 'claude')
        with store.lock('task:' + tid_rk):
            attach.handle(store, 'stop', dict(pay_rk, stop_hook_active=True, last_assistant_message='Answered.'), 'claude')
        supervision.continue_turn(store, tid_rk, 'rk1')     # …but the turn was sent back after all: it goes on
        count = len(typed)
        inside_rk = attach.handle(store, 'prompt', dict(pay_rk, prompt='Add PDF export for the report'), 'claude')
        check('control: a turn sent back after that Stop is still running: the request is not handed off',
              (inside_rk or {}).get('decision') != 'block' and len(typed) == count, inside_rk)
    finally:
        typist.detect, typist.spawn = real_detect, real_spawn
        continuity.set_handoff_mode(store, 'tell')

    print('③-c after a failed automatic /clear: the request is done exactly once, by whichever session runs next')
    typed = []
    try:
        typist.detect = lambda env=None: fake
        typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
        continuity.set_handoff_mode(store, 'auto')
        # (c) the old session runs another turn: the held request comes back to it, and not to a later fresh session
        root_n = make_repo(base, 'repo-held')
        attach.set_switch(store, 'on', root_n)
        tid_n, pay_n, _, _ = tell(store, root_n, base, 'n1')
        attach.handle(store, 'prompt', dict(pay_n, prompt='Add CSV export with one row per item'), 'claude')
        continuity.auto_failed(store, tid_n, 'the fresh session did not take the task over within 25s')
        nxt = attach.handle(store, 'prompt', dict(pay_n, prompt='What is left to do?'), 'claude')
        brief = (nxt or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
        check('the old session runs another turn: its brief holds the request for it (HELD REQUEST)',
              'HELD REQUEST' in brief and 'one row per item' in brief, brief[-500:])
        check('…served to the old session once', store.get(tid_n)['data']['carried_prompt'].get('served_to') == 'n1')
        end_turn(store, pay_n)
        count = len(typed)
        again = attach.handle(store, 'prompt', dict(pay_n, prompt='이어서 진행해'), 'claude')
        check("…and that session's next request no longer holds it (the turn that did it is over)",
              not any(l.startswith('HELD') for l in continuity.handoff_lines(store.get(tid_n)['data'], 'cosmos-orbit', tid_n)))
        state_n = store.get(tid_n)['data']['handoff_state']
        # 2026-11-24: a failed attempt is tried again (RETRY_LIMIT) instead of waiting for the user's /clear for good
        check('…that next request starts attempt 2 of the handoff (it used to wait for a manual /clear)',
              (again or {}).get('decision') == 'block' and state_n.get('state') == 'auto' and state_n.get('attempts') == 2
              and len(typed) == count + 1, (again, state_n, len(typed) - count))
        end_turn(store, pay_n)
        count = len(typed)
        start = attach.handle(store, 'session-start', {'cwd': str(root_n), 'session_id': 'n2', 'source': 'clear'}, 'claude')
        brief = start['hookSpecificOutput']['additionalContext'] if start else ''
        carried_line = next((l for l in brief.split('\n') if l.startswith('CARRIED OVER')), '')
        check('…a fresh session after /clear takes the task, gets the new request, and is not told to do the held one '
              'again (the 11:01 defect)',
              (store.session_task('n2') or {}).get('task_id') == tid_n and '이어서 진행해' in carried_line
              and 'one row per item' not in carried_line and len(typed) == count, (brief[-300:], len(typed) - count))
        # (b) the user clears by hand after the failure: the fresh session takes it and starts by itself
        root_p = make_repo(base, 'repo-failed-clear')
        attach.set_switch(store, 'on', root_p)
        tid_p, pay_p, _, _ = tell(store, root_p, base, 'p1')
        attach.handle(store, 'prompt', dict(pay_p, prompt='Add PDF export with page numbers'), 'claude')
        continuity.auto_failed(store, tid_p, 'the fresh session did not take the task over within 25s')
        count = len(typed)
        start = attach.handle(store, 'session-start', {'cwd': str(root_p), 'session_id': 'p2', 'source': 'clear'}, 'claude')
        brief = start['hookSpecificOutput']['additionalContext'] if start else ''
        state = store.get(tid_p)['data']['handoff_state']
        check('a /clear after the failure: the fresh session takes the task, its brief carries the request',
              (store.session_task('p2') or {}).get('task_id') == tid_p and 'CARRIED OVER' in brief
              and state.get('adopted_from') == 'auto_failed', (brief[-300:], state))
        check('…and Orbit types the carry line once its input is empty (no typist was waiting: the 10-minute stall)',
              len(typed) == count + 1 and typed[-1][1] == typist.carry_steps() and typed[-1][2] == tid_p,
              typed[count:])
        attach.handle(store, 'session-start', {'cwd': str(root_p), 'session_id': 'p2', 'source': 'resume'}, 'claude')
        check('…once: another SessionStart of that session types nothing more', len(typed) == count + 1, len(typed) - count)
        # control: an automatic handoff that worked leaves the carry line to its own typist
        root_q = make_repo(base, 'repo-auto-ok')
        attach.set_switch(store, 'on', root_q)
        tid_q, pay_q, _, _ = tell(store, root_q, base, 'q1')
        attach.handle(store, 'prompt', dict(pay_q, prompt='Add XLSX export with one sheet per month'), 'claude')
        count = len(typed)
        attach.handle(store, 'session-start', {'cwd': str(root_q), 'session_id': 'q2', 'source': 'clear'}, 'claude')
        check('control: after a working automatic /clear nothing extra is typed (its typist types the carry line)',
              (store.session_task('q2') or {}).get('task_id') == tid_q and len(typed) == count, len(typed) - count)
    finally:
        typist.detect, typist.spawn = real_detect, real_spawn
        continuity.set_handoff_mode(store, 'tell')
    tmux_t = {'kind': 'tmux', 'cli': 'tmux', 'target': '%3'}
    seen = []
    ran = typist.run(tmux_t, typist.carry_steps(), runner=lambda argv: 0, sleep=lambda s: None,
                     deliver=lambda terminal, wait, line: seen.append(line) or ('woken', [['typed', line]]))
    check('the carry step types the carry line through wake.deliver (empty input only)',
          seen == [typist.CARRY_LINE] and ran == [['typed', typist.CARRY_LINE]], (seen, ran))
    try:
        typist.run(tmux_t, typist.carry_steps(), runner=lambda argv: 0, sleep=lambda s: None,
                   deliver=lambda terminal, wait, line: ('expired_typing', []))
        error = None
    except RuntimeError as failure:
        error = str(failure)
    check('…the user kept typing until the wait ran out: nothing typed, the failure is reported (control)',
          error and 'expired_typing' in error, error)

    print('③-d a session that took a task at its start and sat idle does not fold next-day work into it (2026-11-05)')
    # Observed: the fresh session took the harness task at 11-04 14:54 (after a failed automatic /clear) and sat idle;
    # at 11-05 10:38 the user used that pane for unrelated product work, which Orbit recorded as corrections of the
    # harness task; the stop guard demanded harness claims and the 11:49 handoff carried the harness goal.
    def bound_hours_ago(session, hours):
        from datetime import datetime, timedelta, timezone
        stamp = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with store.db:
            store.db.execute('UPDATE session_tasks SET at=? WHERE session=?', (stamp, session))
    other = 'Build the content studio web page: series, episodes and video production steps'
    for name, hours, line, takes in (('idle-day', 20, other, False), ('idle-carry', 20, typist.CARRY_LINE, True),
                                     ('idle-soon', 2, other, True)):
        root_s = make_repo(base, 'repo-' + name)
        attach.set_switch(store, 'on', root_s)
        tid_s, pay_s, _, _ = tell(store, root_s, base, name + '-1')
        fresh = name + '-2'
        attach.handle(store, 'session-start', {'cwd': str(root_s), 'session_id': fresh, 'source': 'clear'}, 'claude')
        took = (store.session_task(fresh) or {}).get('task_id') == tid_s
        bound_hours_ago(fresh, hours)
        before = len(store.get(tid_s)['data']['prompts'])
        attach.handle(store, 'prompt', {'cwd': str(root_s), 'session_id': fresh, 'prompt': line}, 'claude')
        after = store.get(tid_s)['data']
        now_bound = (store.session_task(fresh) or {}).get('task_id')
        if takes:
            check('%s: %dh, %s → the request stays with the task it took (control)' % (name, hours, 'carry line' if line == typist.CARRY_LINE else 'a request'),
                  took and now_bound == tid_s and len(after['prompts']) == before + 1, (took, now_bound, len(after['prompts']) - before))
        else:
            new = store.get(now_bound) if now_bound else None
            check('idle-day: 20h idle after taking the task, an unrelated request is not recorded on it (the incident)',
                  took and len(after['prompts']) == before and now_bound and now_bound != tid_s, (took, now_bound, len(after['prompts']) - before))
            check('…it starts its own task with that request', new is not None and new['prompt'].startswith('Build the content studio'),
                  new and new['prompt'][:60])
            check('…the old task is released, not offered again (no open invitation)',
                  after['handoff_state'].get('state') == 'released' and not continuity.invitation_open(after['handoff_state'])
                  and 'adoption_released' in kinds(store, tid_s), after['handoff_state'])
    root_w = make_repo(base, 'repo-worked')
    attach.set_switch(store, 'on', root_w)
    tid_w, pay_w, _, _ = tell(store, root_w, base, 'worked-1')
    attach.handle(store, 'session-start', {'cwd': str(root_w), 'session_id': 'worked-2', 'source': 'clear'}, 'claude')
    attach.handle(store, 'prompt', {'cwd': str(root_w), 'session_id': 'worked-2', 'prompt': 'Continue with the remaining tests in tests/test_mod.py'}, 'claude')
    bound_hours_ago('worked-2', 20)
    attach.handle(store, 'prompt', {'cwd': str(root_w), 'session_id': 'worked-2', 'prompt': 'Also add a CSV export to the report module'}, 'claude')
    check('control: a session that worked on the task keeps it a day later (only an idle takeover is released)',
          (store.session_task('worked-2') or {}).get('task_id') == tid_w
          and store.get(tid_w)['data']['prompts'][-1]['text'].startswith('Also add a CSV'), store.session_task('worked-2'))

    print('③-f Codex: the order measured in codex-cli 0.166 (tmux, 2026-11-05)')
    logo = '\n'.join('   ' + row for row in ('⣀⣤⣤⣤⣀⣀⣀⣀⣀⣀', '⣠⣶⣿⣿⣿⣿⣿⣿⣿⣿⣦⣤⣤⣤', '⢀⣾⣿⣿⠿⠋⠉⠉⢉⣭⣿⣿⣿⣿', '⣀⣾⣿⣿⠃ ⣀⣴⣾⣿⣿⡿⠟⠋⣿⣿'))
    footer = '\n\n  GPT-6-Astra low · /repo\n  ← for agents · ? for shortcuts\n'  # a blank row under the input (measured)
    old_screen = ('  >_ OpenAI Codex (v0.166.0)\n› reply with the single word PONG\n• PONG\n  Worked for 3s\n'
                  '■ Blocked by hook · Orbit: handing off\n› Ask Codex to do anything' + footer)
    where = ('• PONG\n  Where should the new conversation run?\n'
             '› 1. Use current Git worktree  Keep using the current working directory\n'
             '  2. Create new Git worktree   Create a separate checkout of this repository\n  enter select · esc back\n')
    fresh = logo + '\n› Ask Codex to do anything' + footer
    typing = old_screen.replace('› Ask Codex to do anything', '› and also the chart')

    def codex_run(screens, steps=(('codex_new', 40.0),), adopted=None, deliver=None, find=lambda t, e: None, argv=None):
        """typist.run over a list of screens (the last one stays); returns (typed keys, error)."""
        clock, queue = [0.0], [screens[0]] + list(screens)   # the pane check and the first look see the same screen
        def screen(where):
            return queue.pop(0) if len(queue) > 1 else queue[0]
        keys = []
        def runner(command):
            keys.append(command[-1])
            if argv is not None:
                argv.append(command)
            return 0
        try:
            typist.run(tmux_t, list(steps), runner=runner,
                       sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0], screen=screen,
                       adopted=adopted, deliver=deliver, find=find)
            return keys, None
        except RuntimeError as failure:
            return keys, str(failure)

    keys, error = codex_run([old_screen, where, fresh])
    check('git repository: /new, Enter, Enter on the "where" question (current worktree), then a fresh conversation',
          keys == ['/new', 'Enter', 'Enter'] and error is None, (keys, error))
    keys, error = codex_run([old_screen, fresh])
    check('no question (not a Git repository): /new and Enter only', keys == ['/new', 'Enter'] and error is None, (keys, error))
    keys, error = codex_run([old_screen, old_screen])
    check('the screen never shows a fresh conversation: it stops, the carry line is not typed (control)',
          keys == ['/new', 'Enter'] and error and 'not typed' in error, (keys, error))
    keys, error = codex_run([typing])
    check('the user is typing in the old session: nothing is typed at all (control)', keys == [] and error, (keys, error))
    blocked_fresh = logo + '\n• Blocked by hook\n  └ Orbit: handing off\n› Ask Codex to do anything' + footer
    keys, error = codex_run([blocked_fresh])
    check('a screen that already looked fresh before /new (its first prompt was blocked) is not taken for the new one (control)',
          keys == ['/new', 'Enter'] and error, (keys, error))
    expect = 'reply with the single word PONG'
    keys, error = codex_run([fresh], steps=(('codex_new', {'wait': 40.0, 'expect': expect}),))
    check("the pane the hook named does not show the block, and no other does: nothing is typed (Codex's daemon "
          "named a pane closed minutes before, 2026-11-05)", keys == [] and error and 'nothing was typed' in error, (keys, error))
    real = [old_screen, old_screen, where, fresh]           # the pane Codex actually runs in
    def by_pane(where_):
        if where_['target'] != '%271':
            return "can't find pane: %260"                   # the pane the daemon's environment named
        return real.pop(0) if len(real) > 1 else real[0]
    moved, clock_m = [], [0.0]
    try:
        typist.run(tmux_t, [('codex_new', {'wait': 40.0, 'expect': expect})], runner=lambda a: moved.append(a) or 0,
                   sleep=lambda s_: clock_m.__setitem__(0, clock_m[0] + s_), clock=lambda: clock_m[0], screen=by_pane,
                   find=lambda t, e: dict(t, target='%271'))
        error = None
    except RuntimeError as failure:
        error = str(failure)
    check('…when exactly one other pane shows it, the typing goes there (and only there)',
          [m[-1] for m in moved] == ['/new', 'Enter', 'Enter'] and error is None
          and all(m[m.index('-t') + 1] == '%271' for m in moved), (moved, error))
    screens = {'%1': old_screen, '%2': fresh, '%3': old_screen.replace('PONG', 'PING')}
    one = typist.find_pane(tmux_t, expect, lister=lambda: ['%1', '%2'], reader=screens.get)
    two = typist.find_pane(tmux_t, 'reply with the single word P', lister=lambda: ['%1', '%3'], reader=screens.get)
    check('find_pane: the one pane showing this block is found; two that match → none (control: never a guess)',
          (one or {}).get('target') == '%1' and two is None, (one, two))
    # cmux (the user's terminal): the same correction, by the screens of every terminal surface (2026-11-06)
    cmux_t = {'kind': 'cmux', 'cli': '/cmux', 'target': 'DAEMON-SURFACE'}
    tree = {'windows': [{'workspaces': [
        {'panes': [{'surfaces': [{'id': 'S-OLD', 'type': 'terminal'}, {'id': 'S-WEB', 'type': 'browser'}]}]},
        {'panes': [{'surfaces': [{'id': 'S-CODEX', 'type': 'terminal'}]}, {'surfaces': [{'id': 'S-PING', 'type': 'terminal'}]}]}]}]}
    surfaces = {'S-OLD': fresh, 'S-WEB': old_screen, 'S-CODEX': old_screen, 'S-PING': old_screen.replace('PONG', 'PING')}
    calls, saved_run = [], wake._run
    def fake_run(argv):
        calls.append(argv)
        if argv[1:] == ['--json', '--id-format', 'both', 'tree', '--all']:
            return 0, json.dumps(tree)
        if argv[1] == 'read-screen' and argv[3] in surfaces:
            return 0, surfaces[argv[3]]
        return 1, 'Error: not_found: Surface not found'
    try:
        wake._run = fake_run
        found_c = typist.find_pane(cmux_t, expect)
        both_c = typist.find_pane(cmux_t, 'reply with the single word P')
    finally:
        wake._run = saved_run
    check('cmux: the one terminal surface showing this block is found across workspaces (was: never looked, so the '
          'handoff fell back to telling)', (found_c or {}).get('target') == 'S-CODEX'
          and (found_c or {}).get('kind') == 'cmux', found_c)
    check('…two surfaces that match → none (control: never a guess); a browser surface is never read',
          both_c is None and not any('S-WEB' in c for c in calls), (both_c, calls))
    check('…each surface is read whole, as tmux capture-pane reads a pane (read-screen --surface ID --lines %d)'
          % getattr(wake, 'CMUX_READ_LINES', 0),
          ['/cmux', 'read-screen', '--surface', 'S-CODEX', '--lines', str(getattr(wake, 'CMUX_READ_LINES', 0))] in calls,
          calls)
    try:
        wake._run = lambda argv: (1, 'Error: socket') if 'tree' in argv else (0, old_screen)
        gone = typist.find_pane(cmux_t, expect)
        wake._run = lambda argv: (0, 'not json') if 'tree' in argv else (0, old_screen)
        garbled = typist.find_pane(cmux_t, expect)
    finally:
        wake._run = saved_run
    check('…cmux unreachable or answering garbage: none, nothing to type into (control)', gone is None and garbled is None,
          (gone, garbled))
    moved_c, clock_c = [], [0.0]
    real_c = [old_screen, old_screen, where, fresh]
    def by_surface(where_):
        if where_['target'] != 'S-CODEX':
            return ''                                         # read-screen failed: the daemon's surface is gone
        return real_c.pop(0) if len(real_c) > 1 else real_c[0]
    try:
        typist.run(cmux_t, [('codex_new', {'wait': 40.0, 'expect': expect})], runner=lambda a: moved_c.append(a) or 0,
                   sleep=lambda s_: clock_c.__setitem__(0, clock_c[0] + s_), clock=lambda: clock_c[0], screen=by_surface,
                   find=lambda t, e: typist.find_pane(t, e, lister=lambda: ['DAEMON-SURFACE', 'S-CODEX'],
                                                     reader=lambda p: by_surface(dict(t, target=p))))
        error = None
    except RuntimeError as failure:
        error = str(failure)
    check('…and the Codex order then types only into that surface (send-panel/send-key-panel --panel S-CODEX)',
          error is None and len(moved_c) == 3
          and all(m[m.index('--panel') + 1] == 'S-CODEX' for m in moved_c), (moved_c, error))
    # A tall cmux pane (measured 2026-11-06, 47 rows): the logo sits above the bottom 14 rows, and cmux read-screen
    # returns only the bottom --lines rows. The typist gave up after /new although the screen was a fresh conversation.
    gap = '\n'.join([' '] * 25)
    tall_old = ('  >_ OpenAI Codex (v0.166.0)\n' + gap + '\n› Add subtract to calc.py\n'
                '■ Blocked by hook · Orbit: handing off\n' + gap + '\n› Ask Codex to do anything' + footer)
    tall_fresh = '  >_ OpenAI Codex (v0.166.0)\n' + logo + '\n' + gap + '\n› Ask Codex to do anything' + footer
    tall = [tall_old, tall_old, where, tall_fresh]
    def cmux_read(argv):
        rows = (tall.pop(0) if len(tall) > 1 else tall[0]).split('\n')
        return '\n'.join(rows[-int(argv[argv.index('--lines') + 1]):])
    typed_t, clock_t = [], [0.0]
    try:
        typist.run(dict(cmux_t, target='S-TALL'), [('codex_new', {'wait': 40.0, 'expect': 'Add subtract to calc.py'})],
                   runner=lambda a: typed_t.append(a) or 0, sleep=lambda s_: clock_t.__setitem__(0, clock_t[0] + s_),
                   clock=lambda: clock_t[0], screen=lambda where_: cmux_read(wake.screen_command(where_)))
        error = None
    except RuntimeError as failure:
        error = str(failure)
    check('cmux: a tall pane whose logo is above the bottom 14 rows is seen as the fresh conversation (the real pane: '
          '"no fresh Codex conversation within 40s" with the fresh conversation on screen)',
          error is None and [t[-1] for t in typed_t] == ['/new', 'enter', 'enter'], (typed_t, error))
    short_old = logo + '\n› Add subtract to calc.py\n■ Blocked by hook · Orbit: handing off\n› Ask Codex to do anything' + footer
    keys, error = codex_run([short_old, short_old.replace('handing off', 'handing off ')])
    check('…a short old conversation shows its logo too: while its block is on screen it is never the fresh one (control)',
          keys == ['/new', 'Enter'] and error and 'not typed' in error, (keys, error))
    delivered = []
    keys, error = codex_run([old_screen, where, fresh], steps=typist.handoff_steps('codex'), adopted=lambda: True,
                            deliver=lambda terminal, wait, line: delivered.append(line) or ('woken', [['typed', line]]))
    check('the whole Codex order: /new, the question, the carry line once the conversation is fresh, the takeover',
          keys == ['/new', 'Enter', 'Enter'] and delivered == [typist.CARRY_LINE] and error is None, (keys, delivered, error))
    keys, error = codex_run([old_screen, where, fresh], steps=typist.handoff_steps('codex'), adopted=lambda: False,
                            deliver=lambda terminal, wait, line: ('woken', [['typed', line]]))
    check('…no takeover after the carry line: reported as a failure (the user is then told)', error and 'take the task over' in error, error)
    # 2026-11-09: the supervisor hands off by itself when work remains; no request was blocked, so no block is on screen.
    stopped = old_screen.replace('■ Blocked by hook · Orbit: handing off\n', '')
    keys, error = codex_run([stopped, where, fresh], steps=typist.handoff_steps('codex', expect=None), adopted=lambda: True,
                            deliver=lambda terminal, wait, line: ('woken', [['typed', line]]))
    check('supervisor handoff (expect None): /new in the pane the supervisor read as stopped, the question, a fresh conversation',
          keys == ['/new', 'Enter', 'Enter'] and error is None, (keys, error))
    keys, error = codex_run([stopped], steps=(('codex_new', {'wait': 40.0, 'expect': ''}),))
    check('…control: a handoff from a prompt still types only where the block is on screen',
          keys == [] and error and 'nothing was typed' in error, (keys, error))

    cx = {'kind': 'tmux', 'cli': 'tmux', 'target': '%CX'}
    typed = []
    try:
        typist.detect = lambda env=None: cx
        typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
        continuity.set_handoff_mode(store, 'auto')
        root_x = make_repo(base, 'repo-codex-flow')
        attach.set_switch(store, 'on', root_x)
        old_pay = {'cwd': str(root_x), 'session_id': 'cx1'}
        attach.handle(store, 'session-start', dict(old_pay, source='startup'), 'codex')
        attach.handle(store, 'prompt', dict(old_pay, prompt='Refactor app.py into a module with tests and keep the output identical'), 'codex')
        tid_x = attach.current_task(store, root_x)['id']
        with store.lock('task:' + tid_x):
            t = store.get(tid_x)
            t['data']['handoff_state'] = {'session': 'cx1', 'state': 'checkpointed', 'tokens': 210000, 'limit': 200000, 'at': now()}
            store.save(t, t['status'], 'test_setup', {})
        told_x = None
        for active in (False, True, True):                  # until the Stop hook lets the turn end, as a host does
            told_x = attach.handle(store, 'stop', dict(old_pay, stop_hook_active=active,
                                                       last_assistant_message='Moved the parser into mod.py.'), 'codex')
            if (told_x or {}).get('decision') != 'block':
                break
        check('Codex in auto mode: the Stop hook says the next request hands off by itself',
              'starts a fresh context by itself' in (told_x or {}).get('systemMessage', ''), told_x)
        blocked = attach.handle(store, 'prompt', dict(old_pay, prompt='Add CSV export for the report'), 'codex')
        check('…the next request is blocked and carried; the typist is started for this pane and knows the request',
              (blocked or {}).get('decision') == 'block' and len(typed) == 1 and typed[0][0] == cx
              and dict(typed[0][1]).get('codex_new', {}).get('expect') == 'Add CSV export for the report', (blocked, typed))
        mark = (store.get(tid_x)['data'].get('supervision') or {}).get('cx1') or {}
        check('a prompt Orbit blocked runs no turn, so no Stop comes: its turn is closed at once (e2e run 2, 2026-11-05)',
              not mark.get('turn_open'), mark)
        stray = attach.handle(store, 'prompt', dict(old_pay, prompt=typist.CARRY_LINE), 'codex')
        check('a carry line that reached the session being handed off is blocked, not run there (the safety net)',
              (stray or {}).get('decision') == 'block'
              and all(p['text'] != typist.CARRY_LINE for p in store.get(tid_x)['data']['prompts']), stray)
        # e2e run 1 → run 2: the typing failed, the handoff was made ready again, and the next request was taken for
        # one typed during a turn (the blocked prompt's turn never closed): it ran in the old context.
        continuity.auto_failed(store, tid_x, 'no fresh Codex conversation within 40s')
        with store.lock('task:' + tid_x):
            t = store.get(tid_x)
            t['data']['handoff_state'] = dict(t['data']['handoff_state'], state='checkpointed')
            store.save(t, t['status'], 'test_setup', {})
        count = len(typed)
        again = attach.handle(store, 'prompt', dict(old_pay, prompt='Add CSV export for the report'), 'codex')
        check('…so the next request after a failed attempt hands off again, not deferred as "during a turn"',
              (again or {}).get('decision') == 'block' and len(typed) == count + 1
              and 'handoff_deferred' not in kinds(store, tid_x)[-6:], (again, kinds(store, tid_x)[-6:]))
        typist.detect = lambda env=None: dict(cx, target='%OTHER')
        attach.handle(store, 'session-start', {'cwd': str(root_x), 'session_id': 'cx-other', 'source': 'startup'}, 'codex')
        check('a new Codex session in another pane does not take it (control)',
              (store.session_task('cx-other') or {}).get('task_id') != tid_x)
        typist.detect = lambda env=None: cx
        start = attach.handle(store, 'session-start', {'cwd': str(root_x), 'session_id': 'cx2', 'source': 'startup'}, 'codex')
        line = attach.handle(store, 'prompt', {'cwd': str(root_x), 'session_id': 'cx2', 'prompt': typist.CARRY_LINE}, 'codex')
        brief = ((start or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
                 + (line or {}).get('hookSpecificOutput', {}).get('additionalContext', ''))
        check("the fresh Codex session (its SessionStart comes with the carry line, source startup) takes it over, "
              "and its brief carries the request",
              (store.session_task('cx2') or {}).get('task_id') == tid_x and 'CARRIED OVER' in brief
              and 'CSV export' in brief and (line or {}).get('decision') != 'block', (store.session_task('cx2'), brief[-300:]))
    finally:
        typist.detect, typist.spawn = real_detect, real_spawn
        continuity.set_handoff_mode(store, 'tell')

    print('③-g background handoff through the Claude Code mod: nothing typed, exactly one of mod and typist acts')
    typed = []
    try:
        typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
        continuity.set_handoff_mode(store, 'auto')

        def ready(name, session, terminal):
            typist.detect = lambda env=None: terminal
            root_ = make_repo(base, name)
            attach.set_switch(store, 'on', root_)
            tid_, pay_, _, _ = tell(store, root_, base, session)
            end_turn(store, pay_)
            return tid_, pay_, root_

        tid_a, pay_a, _ = ready('repo-mod-absent', 'ma1', fake)
        attach.handle(store, 'prompt', dict(pay_a, prompt='Add CSV export for the report'), 'claude')
        check('no mod in the session: the typist types at once, no grace (control: no delay without the mod)',
              typed and 'mod_grace' not in [k for k, _ in typed[-1][1]], typed[-1][1][:3] if typed else None)
        tid_m, pay_m, root_m = ready('repo-mod', 'mm1', fake)
        continuity.mod_hello(store, 'mm1')
        count = len(typed)
        out = attach.handle(store, 'prompt', dict(pay_m, prompt='Add CSV export for the report'), 'claude')
        steps = typed[-1][1] if len(typed) > count else []
        check('the mod is loaded: blocked and carried, the typist first gives the mod its grace',
              (out or {}).get('decision') == 'block' and out['reason'].startswith(continuity.HANDOFF_PREFIX)
              and [k for k, _ in steps][:2] == ['wait', 'mod_grace'], (out, steps[:3]))
        took, why = continuity.claim_handoff(store, 'mm1', 'mod')
        check('the mod takes it (handoff-claim)', took == tid_m and not why, why)
        check('…then the typist stands down (exactly one acts)', continuity.typist_claim(store, tid_m) == 'mod')
        keys, clock_g = [], [0.0]
        typist.run(fake, [tuple(x) for x in steps], runner=lambda a: keys.append(a) or 0,
                   sleep=lambda s_: clock_g.__setitem__(0, clock_g[0] + s_), clock=lambda: clock_g[0],
                   adopted=lambda: True, claim=lambda wait: 'mod')
        check('…and types nothing at all: it only watches the takeover', keys == [], keys)
        try:
            typist.run(fake, [tuple(x) for x in steps], runner=lambda a: keys.append(a) or 0,
                       sleep=lambda s_: clock_g.__setitem__(0, clock_g[0] + s_), clock=lambda: clock_g[0],
                       adopted=lambda: False, claim=lambda wait: 'mod')
            failed = None
        except RuntimeError as error:
            failed = str(error)
        check('…the mod took it but no fresh session took the task over: reported (the user is then told)',
              failed and 'take the task over' in failed and keys == [], (failed, keys))
        tid_t, pay_t, _ = ready('repo-mod-late', 'mt1', fake)
        continuity.mod_hello(store, 'mt1')
        attach.handle(store, 'prompt', dict(pay_t, prompt='Add CSV export for the report'), 'claude')
        check('the grace ran out first: the typist takes it …', continuity.typist_claim(store, tid_t) == 'typist')
        late, why_late = continuity.claim_handoff(store, 'mt1', 'mod')
        check('…and the mod is refused (it must not clear a session the typist is typing into)',
              late is None and 'typist' in why_late, why_late)
        tid_p, pay_p, root_p = ready('repo-mod-plain', 'mp1', None)       # no cmux, no tmux
        continuity.mod_hello(store, 'mp1')
        count = len(typed)
        out = attach.handle(store, 'prompt', dict(pay_p, prompt='Add CSV export for the report'), 'claude')
        check('a plain terminal with the mod: still handed off (the mod clears it), the typist only watches',
              (out or {}).get('decision') == 'block' and len(typed) == count + 1 and typed[-1][0] is None
              and store.get(tid_p)['data']['handoff_state'].get('panel') is None, (out, typed[-1][:1] if typed else None))
        took_p, _ = continuity.claim_handoff(store, 'mp1', 'mod')
        start = attach.handle(store, 'session-start', {'cwd': str(root_p), 'session_id': 'mp2', 'source': 'clear'}, 'claude')
        brief = (start or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
        check("…the session the mod's /clear starts takes the task over and its brief carries the request",
              took_p == tid_p and (store.session_task('mp2') or {}).get('task_id') == tid_p and 'CARRIED OVER' in brief,
              (took_p, store.session_task('mp2'), brief[-200:]))
        tid_n, pay_n, _ = ready('repo-plain-no-mod', 'mn1', None)
        count = len(typed)
        out = attach.handle(store, 'prompt', dict(pay_n, prompt='Add CSV export for the report'), 'claude')
        check('a plain terminal without the mod: the request goes through, nothing is spawned (control)',
              (out or {}).get('decision') != 'block' and len(typed) == count, out)
        orbit = [sys.executable, str(ROOT / 'bin' / 'cosmos-orbit'), '--home', str(store.home)]
        off = subprocess.run(orbit + ['context', 'background', 'off'], capture_output=True, text=True)
        tid_o, pay_o, _ = ready('repo-mod-off', 'mo1', fake)
        continuity.mod_hello(store, 'mo1')
        count = len(typed)
        attach.handle(store, 'prompt', dict(pay_o, prompt='Add CSV export for the report'), 'claude')
        refused_o, why_o = continuity.claim_handoff(store, 'mo1', 'mod')
        check('background off (cosmos-orbit context background off): the mod is ignored, the typist types at once, '
              'a mod claim is refused', off.returncode == 0 and '"background": false' in off.stdout
              and len(typed) == count + 1 and 'mod_grace' not in [k for k, _ in typed[-1][1]]
              and refused_o is None and 'off' in why_o, (off.stdout[-80:], why_o))
        on = subprocess.run(orbit + ['context', 'background', 'on'], capture_output=True, text=True)
        shown = subprocess.run(orbit + ['context', 'background'], capture_output=True, text=True)
        check('…background on again, and the switch shows its state (control)',
              on.returncode == 0 and continuity.background_on(store) and '"background": true' in shown.stdout, shown.stdout[-80:])
        cli = orbit + ['handoff-claim']
        hello = subprocess.run(cli + ['--hello', '--session', 'mc1'], capture_output=True, text=True)
        tid_c, pay_c, _ = ready('repo-mod-cli', 'mc1', fake)
        attach.handle(store, 'prompt', dict(pay_c, prompt='Add CSV export for the report'), 'claude')
        first = subprocess.run(cli + ['--session', 'mc1'], capture_output=True, text=True)
        other = subprocess.run(cli + ['--session', 'nobody'], capture_output=True, text=True)
        check('the command line: --hello says the prefix, a claim returns the carry line, a session with no waiting '
              'handoff is refused (exit 1)',
              hello.returncode == 0 and continuity.HANDOFF_PREFIX in hello.stdout and first.returncode == 0
              and typist.CARRY_LINE in first.stdout and other.returncode == 1,
              (hello.stdout[-120:], first.stdout[-160:], other.returncode, first.stderr[-200:]))
    finally:
        typist.detect, typist.spawn = real_detect, real_spawn
        continuity.set_handoff_mode(store, 'tell')

    print('③-h the fresh session starts outside any repository (the host was launched one folder up)')
    # Observed 2026-11-06 17:03 / 20:01 / 23:45 and 11-07 16:57: the agent had cd'd into a repository, the mod
    # cleared, the fresh session started in the non-repository folder the host was launched in, its hooks stayed
    # silent, nothing took the task over, and the carry line arrived with no request behind it.
    typed = []
    try:
        typist.spawn = lambda terminal, steps, log, home=None, task=None: typed.append((terminal, steps, task))
        continuity.set_handoff_mode(store, 'auto')
        typist.detect = lambda env=None: fake
        launch = base / 'launch-folder'                 # many repositories, itself none
        launch.mkdir()
        root_u = make_repo(launch, 'repo-up')
        attach.set_switch(store, 'on', root_u)
        tid_u, pay_u, _, _ = tell(store, root_u, base, 'up1')
        end_turn(store, pay_u)
        continuity.mod_hello(store, 'up1')
        out = attach.handle(store, 'prompt', dict(pay_u, prompt='Add CSV export for the report'), 'claude')
        took_u, _ = continuity.claim_handoff(store, 'up1', 'mod')
        check('setup: blocked, carried, and the mod holds the handoff',
              (out or {}).get('decision') == 'block' and took_u == tid_u, out)
        check('…no session took it over yet: the mod must not submit the carry line', continuity.taken_over(store, tid_u) is None)
        typist.detect = lambda env=None: dict(fake, target='PANEL-OTHER')
        other = attach.handle(store, 'session-start', {'cwd': str(launch), 'session_id': 'up-other', 'source': 'clear'}, 'claude')
        check('control: a fresh session in another pane of the same launch folder stays silent and takes nothing',
              other is None and store.session_task('up-other') is None, (other, store.session_task('up-other')))
        typist.detect = lambda env=None: fake
        start = attach.handle(store, 'session-start', {'cwd': str(launch), 'session_id': 'up2', 'source': 'clear'}, 'claude')
        brief = (start or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
        check('the fresh session in the pane Orbit cleared takes the task although it started outside any repository, '
              'and its brief carries the request',
              (store.session_task('up2') or {}).get('task_id') == tid_u and 'CARRIED OVER' in brief and 'CSV export' in brief,
              (store.session_task('up2'), brief[-300:]))
        check('…and the mod now sees the takeover (it submits the carry line only now)',
              continuity.taken_over(store, tid_u) == 'up2')
        before = len(kinds(store, tid_u))
        line = attach.handle(store, 'prompt', {'cwd': str(launch), 'session_id': 'up2', 'prompt': typist.CARRY_LINE}, 'claude')
        seen = kinds(store, tid_u)[before:]
        check('…the carry line from that folder reaches the task: its turn is the one that does the request',
              (line or {}).get('decision') != 'block' and 'carried_prompt_turn' in seen, (line, seen))
        end_turn(store, {'cwd': str(launch), 'session_id': 'up2'})
        before = len(kinds(store, tid_u))
        attach.handle(store, 'prompt', {'cwd': str(launch), 'session_id': 'up2', 'prompt': 'and add a header row'}, 'claude')
        seen = kinds(store, tid_u)[before:]
        check('a bound session keeps its task while its shell is outside any repository (its request is recorded)',
              any(k in seen for k in ('requirement_added', 'prompt_recorded')), seen)
        stray = attach.handle(store, 'prompt', {'cwd': str(launch), 'session_id': 'up-stray', 'prompt': 'what time is it?'}, 'claude')
        check('control: an unbound session outside any repository stays silent (no task is created there)',
              stray is None and store.session_task('up-stray') is None, stray)
        attach.set_switch(store, 'off', root_u)
        off = attach.handle(store, 'prompt', {'cwd': str(launch), 'session_id': 'up2', 'prompt': 'one more thing'}, 'claude')
        check("control: the task's repository switched off: silent outside it too", off is None, off)
        attach.set_switch(store, 'on', root_u)
        cli_u = [sys.executable, str(ROOT / 'bin' / 'cosmos-orbit'), '--home', str(store.home), 'handoff-claim', '--session', '-']
        yes = subprocess.run(cli_u + ['--taken-over', tid_u], capture_output=True, text=True)
        no = subprocess.run(cli_u + ['--taken-over', tid_b], capture_output=True, text=True)
        check('the command line: --taken-over exits 0 with the fresh session, 1 while none took it',
              yes.returncode == 0 and '"up2"' in yes.stdout and no.returncode == 1, (yes.stdout, no.stdout, yes.stderr[-200:]))
    finally:
        typist.detect, typist.spawn = real_detect, real_spawn
        continuity.set_handoff_mode(store, 'tell')

    print('④ the terminal commands')
    cmux = {'kind': 'cmux', 'cli': 'cmux', 'target': 'P'}
    tmux = {'kind': 'tmux', 'cli': 'tmux', 'target': '%3'}
    check('cmux: send-panel text and raw ctrl+u (0x15; its key event never reached Claude Code), send-key-panel enter', typist.command(cmux, text='/clear') == ['cmux', 'send-panel', '--panel', 'P', '--', '/clear']
          and typist.command(cmux, key='enter') == ['cmux', 'send-key-panel', '--panel', 'P', 'enter']
          and typist.command(cmux, key='ctrl+u') == ['cmux', 'send-panel', '--panel', 'P', '--', '\x15'])
    check('tmux: send-keys -l text, send-keys Enter and C-u', typist.command(tmux, text='/clear') == ['tmux', 'send-keys', '-t', '%3', '-l', '/clear']
          and typist.command(tmux, key='enter') == ['tmux', 'send-keys', '-t', '%3', 'Enter']
          and typist.command(tmux, key='ctrl+u') == ['tmux', 'send-keys', '-t', '%3', 'C-u'])
    check('ctrl+u presses cover every line of the request: a row\'s text, then its line break (measured 2026-11-18: 1 '
          'line 1 press, 3 lines 5), a wrapped row one more, and a margin of two', typist.clear_presses('one line') == 3
          and typist.clear_presses('a\nb\nc') == 7 and typist.clear_presses('x' * 130) == 5
          and typist.clear_presses('a\nb\nc\nd') == 9)
    codex_steps = typist.handoff_steps('codex')
    check('Codex types /new inside its own step (at an empty input, never after ctrl+u: its blocked prompt does not come back)',
          [k for k, _ in codex_steps].count('codex_new') == 1 and ('key', 'ctrl+u') not in codex_steps
          and 'clear' not in [k for k, _ in codex_steps], codex_steps)
    check('detect: nothing outside cmux or tmux (control)', typist.detect({}) is None)
    ran = []
    try:
        typist.run(tmux, typist.handoff_steps('claude', 2), runner=lambda argv: ran.append(argv) or (1 if argv[-1] == '/clear' else 0),
                   sleep=lambda s: None, adopted=lambda: True)
        check('a failed key stops the typing', False)
    except RuntimeError:
        check('a failed key stops the typing (the carry line is never typed after a failed /clear)', not any(typist.CARRY_LINE in a for a in ran))
    ran, ticks = [], iter(range(0, 1000, 5))
    try:
        typist.run(tmux, typist.handoff_steps('claude', 2), runner=lambda argv: ran.append(argv) or 0, sleep=lambda s: None,
                   adopted=lambda: False, clock=lambda: next(ticks))
        check('no takeover → the carry line is not typed', False)
    except RuntimeError as error:
        check('no takeover within the wait → the carry line is not typed into the old session (the observed second defect)',
              not any(typist.CARRY_LINE in a for a in ran) and 'did not take the task over' in str(error), ran)
    ran = []
    typist.run(tmux, typist.handoff_steps('claude', 2), runner=lambda argv: ran.append(argv) or 0, sleep=lambda s: None, adopted=lambda: True)
    check('takeover seen → the carry line is typed (control)', any(typist.CARRY_LINE in a for a in ran))

    print('④-b a failed automatic handoff falls back to telling, and a manual /clear still carries the request')
    root_k = make_repo(base, 'repo-failed')
    attach.set_switch(store, 'on', root_k)
    tid_k, pay_k, _, _ = tell(store, root_k, base, 'k1')
    with store.lock('task:' + tid_k):
        task = store.get(tid_k)
        task['data']['handoff_state'].update(state='auto', auto_at=now())
        task['data']['carried_prompt'] = {'text': 'Add CSV export', 'at': now(), 'from_session': 'k1'}
        store.save(task, task['status'], 'test_setup', {})
    continuity.auto_failed(store, tid_k, 'the fresh session did not take the task over')
    data = store.get(tid_k)['data']
    lines = continuity.handoff_lines(data, 'cosmos-orbit', tid_k)
    check('state auto_failed and the brief asks for a manual /clear', data['handoff_state']['state'] == 'auto_failed'
          and any('did not take effect' in l for l in lines) and 'handoff_auto_failed' in kinds(store, tid_k), lines)
    start = attach.handle(store, 'session-start', {'cwd': str(root_k), 'session_id': 'k2', 'source': 'clear'}, 'claude')
    brief = start['hookSpecificOutput']['additionalContext'] if start else ''
    check('…the manual /clear session takes it over and gets the carried request', (store.session_task('k2') or {}).get('task_id') == tid_k
          and 'Add CSV export' in brief, brief[-300:])

    print('⑤ the CLI switch')
    cli = [sys.executable, str(ROOT / 'bin' / 'cosmos-orbit'), '--home', str(store.home)]
    shown = json.loads(subprocess.run(cli + ['context', 'auto', str(root)], capture_output=True, text=True).stdout)
    check('context auto sets the mode and the view shows it', shown['changed'] == {'handoff_mode': 'auto'} and shown['handoff_mode'] == 'auto', shown)
    shown = json.loads(subprocess.run(cli + ['context', 'tell', str(root)], capture_output=True, text=True).stdout)
    check('context tell sets it back', shown['handoff_mode'] == 'tell' and shown['here']['handoff_at'] == 200_000, shown)

    print('⑥ real typing into a throwaway tmux session')
    if not shutil.which('tmux'):
        print('  skip  tmux is not installed')
    else:
        for label, steps, expected in (
                ('control — the first real run: /clear typed after the restored request joins it',
                 [('text', '/clear'), ('key', 'enter')], ['restored blocked request/clear']),
                ('ctrl+u first: the pane receives /clear and the carry line, each on its own',
                 typist.handoff_steps('claude', 2, settle=0.2), ['/clear', typist.CARRY_LINE])):
            name = 'orbit-verify-%d-%d' % (os.getpid(), len(expected[0]))
            sink = base / ('typed-%d.txt' % len(expected[0]))
            subprocess.run(['tmux', 'new-session', '-d', '-s', name, 'cat > %s' % sink], check=True)
            try:
                pane = subprocess.run(['tmux', 'list-panes', '-t', name, '-F', '#{pane_id}'], capture_output=True, text=True).stdout.strip()
                time.sleep(0.3)
                subprocess.run(['tmux', 'send-keys', '-t', pane, '-l', 'restored blocked request'], check=True)  # like the host
                typist.run({'kind': 'tmux', 'cli': shutil.which('tmux'), 'target': pane}, steps, adopted=lambda: True)
                time.sleep(0.5)
                lines = sink.read_text().splitlines() if sink.exists() else []
                check(label, lines == expected, lines)
            finally:
                subprocess.run(['tmux', 'kill-session', '-t', name], capture_output=True)

    print('\n' + ('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS') + ' · ' + str(base))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
