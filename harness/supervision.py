"""Continue unfinished attached turns, without a model call or interruption of a busy host.

Stop hooks block an unfinished turn. A detached observer covers hosts that return to
an input line anyway, and reviews that finish after the executor has become idle.
Only a known empty terminal is typed into; pause, input requests, off and session
replacement cancel supervision. Unsupported surfaces are reported, never guessed.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

RESUME_LINE = 'Orbit: continue the unfinished task recorded in your ledger.'
POLL = 3.0
MODE_KEY = 'continuation_mode'
MAX_STOP_BLOCKS = 2


def mode(store):
    from .continuity import handoff_mode
    return store.preference(MODE_KEY) or handoff_mode(store)


def configure(store, value=None):
    if value is not None:
        if value not in ('auto', 'tell'):
            raise ValueError('supervision mode is auto or tell')
        store.preference(MODE_KEY, value)
    return {'mode': mode(store), 'source': 'explicit' if store.preference(MODE_KEY) else 'context default',
            'stop_guard': True, 'automatic_terminal_resume': mode(store) == 'auto',
            'supported_terminals': ['cmux', 'tmux']}


def needs_work(task):
    """True when the manager would send the session back to work (unfinished, unverified or returned unmet)."""
    from .manager import diagnose
    return diagnose(task)['resume']


def handoff_pending(task):
    """The live session waits for a handoff: the guard must not send it back to work past the handoff point.
    The same open states as continuity.OPEN_STATES: after a failed automatic /clear (auto_failed) the session
    waits for the user's /clear exactly as after 'told'."""
    from .continuity import OPEN_STATES
    data = task['data']
    state = data.get('handoff_state') or {}
    return (state.get('session') == (data.get('context_live') or {}).get('session')
            and state.get('state') in OPEN_STATES)


def handoff_continues(store, task):
    """The handoff is ready and the work goes on: the supervisor starts the fresh context itself (auto mode only).

    A stop that waits for the user (a question, a decision) is not work going on: needs_work is False there, and the
    handoff keeps waiting for the user's answer, which it then carries (continuity.auto_handoff). The same for a stop
    whose answer asks the user in its own words (answer_waits): the question recorded with a claim is not the only one."""
    from .continuity import handoff_mode, handoff_ready
    data = task['data']
    # handoff_ready: a failed automatic /clear is tried again here too, a bounded number of times (continuity.retry_ready)
    return (handoff_pending(task) and handoff_ready(data.get('handoff_state'))
            and handoff_mode(store) == 'auto' and data.get('host') in ('claude', 'codex') and needs_work(task)
            and not answer_waits(task))


# The answer a turn ended with stays on screen this long before the supervisor's handoff clears it: in proportion to its
# length, between the two bounds. Measured 2026-11-24 15:51 KST: a 1,160-character answer was cleared 1.2 s after it
# was written. The fresh conversation shows the answer's end again (continuity.takeover_notice), so the bound is short.
READ_MIN_SECONDS = 20
READ_CHARS_PER_SECOND = 12     # about 700 characters a minute
READ_MAX_SECONDS = 120


def reading_seconds(chars):
    """Seconds an answer of `chars` characters is left on screen before a handoff; 0 when the stop recorded none."""
    if not chars:
        return 0
    return int(min(READ_MAX_SECONDS, max(READ_MIN_SECONDS, round(chars / READ_CHARS_PER_SECOND))))


def stop_answer(task, session, stop_at=None):
    """The answer of this session's stop at `stop_at` (its last recorded one by default): {'at', 'chars', 'asks'}, or {}
    when that stop recorded none (a record from before answers were kept, or a stop recorded outside the task lock)."""
    mark = (task['data'].get('supervision') or {}).get(session) or {}
    answer = mark.get('answer') or {}
    return answer if answer.get('at') and answer.get('at') == (stop_at or mark.get('stop_at')) else {}


def answer_waits(task, session=None):
    """The session's last turn ended by asking the user something or handing them a choice (attach.asks_user): the
    stop is the user's to answer. Nothing continues or hands off over it; their reply does (continuity.auto_handoff),
    and the end of the answer goes with it."""
    session = session or (task['data'].get('context_live') or {}).get('session')
    return bool(session) and bool(stop_answer(task, session).get('asks'))


def reading_left(task, session, stop_at, at=None):
    """Seconds still left to read the answer of the stop at `stop_at` before a handoff may clear it (0: none left)."""
    from datetime import datetime, timezone
    seconds = reading_seconds(stop_answer(task, session, stop_at).get('chars'))
    if not seconds:
        return 0
    try:
        elapsed = ((at or datetime.now(timezone.utc)) - datetime.fromisoformat(stop_at)).total_seconds()
    except (TypeError, ValueError):
        return 0
    return max(0.0, seconds - elapsed)


def _ended_key(task_id, session):
    return 'turn_ended:%s:%s' % (task_id, session)


def _ended_outside(store, task_id, session, mark):
    """True when this turn ended while the task lock was busy, so its end was recorded outside the task (below)."""
    stamp = store.preference(_ended_key(task_id, session)) or ''
    return bool(stamp) and stamp >= (mark.get('turn_at') or '')


def _stop_at(store, task_id, session, mark):
    """When this session's turn last stopped: the stop recorded in the task, or a later one recorded outside it because
    a review held the task lock. Measured 2026-11-05 01:50 (Codex): the Stop came during a review, only the outside
    record was written, and the supervisor took the newer terminal event for a running turn and left after 15 minutes;
    the session was never told the review's outcome."""
    stamp = mark.get('stop_at') or ''
    outside = store.preference(_ended_key(task_id, session)) or ''
    if outside and outside >= (mark.get('turn_at') or '') and outside > stamp:
        return outside
    return stamp or None


def outcome_text(task):
    """What the user reads when a task's outcome is decided while its session sits at the input line."""
    from .manager import _short
    data = task['data']
    if task['status'] == 'verified':
        from .rounds import offer_open, offer_text
        if offer_open(task):
            return offer_text(task)                      # the round, its verified goals and the three choices
        return 'Orbit: verified - task %s is complete: %s' % (task['id'], _short(data.get('goal') or task['prompt'], 120))
    return 'Orbit: your decision is needed - task %s: %s' % (task['id'], _short(data.get('reason') or 'see the brief', 160))


def names_task(screen, task_id, rows=20):
    """True when the bottom rows of a screen name this task: Orbit's messages at a Stop do ("Task <id>; inspect …")."""
    lines = [line for line in (screen or '').splitlines() if line.strip()]
    return bool(task_id) and task_id in ' '.join(lines[-rows:])


def locate(terminal, task_id, runner, idle=True):
    """The pane the session's hooks named cannot be read: the one other pane whose bottom rows name this task (above an
    empty input line when `idle`: for typing; a notification types nothing), or None (none, or more than one: never a
    guess).

    Codex can run hooks in its app-server daemon, whose environment names the pane the first Codex of that home started
    in (measured 2026-11-05 in tmux: a pane closed minutes before). Measured 2026-11-06 in a real cmux Codex pane whose
    hooks named a surface that did not exist: the review came back unmet, the supervisor read 'unreadable' and the
    session sat at its input line with nothing typed - the stall this module exists to end. The screen is the truth."""
    from . import typist, wake
    found = []
    for pane in typist.list_panes(terminal, runner):
        if pane == terminal['target']:
            continue
        screen = typist.read_pane(terminal, pane, runner)
        if names_task(screen, task_id) and (not idle or wake.read_state(screen) == 'empty'):
            found.append(dict(terminal, target=pane))
    return found[0] if len(found) == 1 else None


def told_mark(task):
    return '%s:%d:%s' % (task['status'], len(task['data'].get('verdicts') or []), task['data'].get('reason_code') or '')


def claim_told(store, task, session):
    """Claim telling this outcome in this session, in one statement: True for the one process that may show it.
    The worker's delivery and a supervisor told at the same moment (measured 2026-11-06: one verdict, two notices one
    second apart, while the pane was being looked for); attention.notice claims the same mark for a question."""
    with store.db:
        return bool(store.db.execute('INSERT INTO preferences(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE '
                                     'SET value=excluded.value WHERE preferences.value IS NOT excluded.value',
                                     ('told:%s:%s' % (task['id'], session), told_mark(task))).rowcount)


def tell(store, task, session, runner=None):
    """Show a decided outcome (verified, or waiting for the user) in the session's terminal, once per outcome."""
    from . import wake
    if task['status'] not in ('verified', 'needs_input') or not session:
        return False
    if store.preference('told:%s:%s' % (task['id'], session)) == told_mark(task):
        return False
    terminal, _ = wake.resolve(store, session=session)
    if not terminal:
        return False
    if not claim_told(store, task, session):           # claimed before anything is shown (see claim_told)
        return False
    run = runner or wake._run
    text = outcome_text(task)
    background = None
    try:                                     # a review that ends after the last Stop has no Stop to carry its line
        from . import followup
        background = followup.stop_line(store, task)
    except Exception:  # noqa: BLE001 - background is optional; the outcome must still be told
        background = None
    if background:
        text += ' · ' + background
    code, _ = run(wake.notify_command(terminal, text))
    if code != 0:                                             # the named pane is gone: the screen names the task
        found = locate(terminal, task['id'], run, idle=False)  # measured: the verdict came while its turn still ran
        if found:
            code, _ = run(wake.notify_command(found, text))
    if code == 0 and background:
        try:
            from . import followup
            followup.mark_announced(store, task)
        except (RuntimeError, ValueError):
            pass
    with store.db:
        store._event(task['id'], 'outcome_told', {'session': session, 'status': task['status'], 'shown': code == 0,
                                                  'layer': 'control'})
    return code == 0


def deliver(store, task, runner=None, launch=None):
    """A review ended: its outcome reaches every live session of the task, however long ago it stopped. A decided
    outcome is shown; unfinished work gets a supervisor that types the continuation at the idle input line."""
    task = store.get(task['id'])
    if task['data'].get('verification_pending') or task['data'].get('mode') != 'attached':
        return
    for row in store.task_sessions(task['id']):
        if row['ended']:
            continue
        try:
            if task['status'] in ('verified', 'needs_input'):
                tell(store, task, row['session'], runner)
            else:
                (launch or ensure)(store, task, row['session'])
        except Exception:  # noqa: BLE001 - delivery never fails the review that produced the outcome
            pass


def _end_outside(store, task_id, session):
    """The task lock is held (an independent review holds it for minutes), but the turn did end: say so where the
    next prompt looks. Measured 2026-11-05 (Codex e2e): the Stop came during the review, 'Another harness process
    owns this task', the turn stayed open, and the next request was taken for one typed during a turn."""
    from .store import now
    store.preference(_ended_key(task_id, session), now())


def stopped_at(store, task, session):
    """When this session's last turn stopped, as the ledger knows it; None while one is open or none was seen."""
    mark = (task['data'].get('supervision') or {}).get(session) or {}
    return _stop_at(store, task['id'], session, mark) if session else None


def begin_turn(store, task, session):
    """A prompt reached the session. True when a turn was already running: the user typed it while the session
    worked (the host delivers it into that turn), so nothing may treat it as a prompt at an idle input line."""
    if not session:
        return False
    from .store import now
    with store.lock('task:' + task['id']):
        task = store.get(task['id'])
        mark = task['data'].setdefault('supervision', {}).setdefault(session, {})
        working = bool(mark.get('turn_open')) and not _ended_outside(store, task['id'], session, mark)
        mark.update(stop_count=0, stop_at=None, turn_open=True, turn_at=now())
        store.save(task, task['status'], 'supervision_turn', {'session': session, 'layer': 'control',
                                                              **({'during_turn': True} if working else {})})
    store.preference(_ended_key(task['id'], session), '')
    return working


def reset_turn(store, task_id, session):
    """A session (re)starts at its input line: a turn left open by a killed or interrupted process is over.
    (An Escape interrupt sends no Stop either: the prompt after one counts as during a turn, so at most that one
    prompt waits for the handoff; it is never lost.)"""
    if not session:
        return
    try:
        with store.lock('task:' + task_id):
            task = store.get(task_id)
            mark = (task['data'].get('supervision') or {}).get(session)
            if mark and mark.get('turn_open'):
                mark['turn_open'] = False
                store.save(task, task['status'], 'supervision_turn_reset', {'session': session, 'layer': 'control'})
    except RuntimeError:
        _end_outside(store, task_id, session)


def continue_turn(store, task_id, session):
    """The Stop hook sent the turn back: it keeps running, so a prompt typed now arrives during a turn."""
    if not session:
        return
    store.preference(_ended_key(task_id, session), '')   # a Stop recorded outside the lock no longer ends it
    with store.lock('task:' + task_id):
        task = store.get(task_id)
        mark = task['data'].setdefault('supervision', {}).setdefault(session, {})
        if not mark.get('turn_open'):
            mark['turn_open'] = True
            store.save(task, task['status'], 'supervision_turn_continued', {'session': session, 'layer': 'control'})


def stop_block(store, task, message=''):
    """Send the session back with the manager's instruction for why it stopped; None when it may stop."""
    if store.paused(task['id']) or handoff_pending(task):
        return None
    from . import manager
    found = manager.diagnose(task, message=message)
    if not found['resume']:
        return None
    session = (task['data'].get('context_live') or {}).get('session')
    mark = task['data'].get('supervision', {}).get(session, {})
    if mark.get('stop_count', 0) > MAX_STOP_BLOCKS:
        return None  # The rate-limited observer takes over; no unbounded synchronous Stop loop.
    return {'decision': 'block', 'reason': manager.instruction(store, task, found)}


def record_stop(store, task, session, said=None):
    """Record that this session's turn stopped, and what its answer was when the Stop gave it (`said`): its length
    and whether it asks the user (in the session's mark), and its end (the task's last_answer, one for the task, which
    the conversation that takes over shows again: continuity.takeover_notice)."""
    if not session:
        return
    from .store import now
    try:
        with store.lock('task:' + task['id']):
            task = store.get(task['id'])
            mark = task['data'].setdefault('supervision', {}).setdefault(session, {})
            mark['stop_at'] = now()
            mark['stop_count'] = mark.get('stop_count', 0) + 1
            mark['turn_open'] = False  # until the Stop hook's reply sends the turn back (continue_turn)
            if said is None:
                mark.pop('answer', None)                 # nothing known about this stop's answer: no older one stands in
            else:
                from .attach import asks_user
                from .continuity import ANSWER_CHARS
                text = str(said).strip()
                mark['answer'] = {'at': mark['stop_at'], 'chars': len(text), 'asks': asks_user(text)}
                if text:
                    task['data']['last_answer'] = {'session': session, 'at': mark['stop_at'],
                                                   'text': text if len(text) <= ANSWER_CHARS else '…' + text[-(ANSWER_CHARS - 1):]}
            store.save(task, task['status'], 'supervision_stop',
                       dict({'session': session, 'layer': 'control'},
                            **({'chars': mark['answer']['chars'], 'asks': mark['answer']['asks']} if mark.get('answer') else {})))
    except RuntimeError:
        _end_outside(store, task['id'], session)
        raise


def tick(store, task_id, session, runner=None, sleep=time.sleep, draft=False):
    """One observation. No typing on busy/unknown/user input; at most once per stopped turn.

    `draft`: asked by the Claude Code mod for a draft the user left alone (hand_off_with_draft): only a handoff may start,
    the one thing that needs no key, and the draft in the input does not hold it back."""
    from . import attach, continuity, typist, wake
    runner = runner or wake._run
    task = store.get(task_id)
    binding = store.session_task(session)
    if not binding or binding['ended'] or binding['task_id'] != task_id:
        return 'session_ended'
    if attach.resolve(store, task['workspace'])[0] != 'on':
        return 'disabled'
    if store.paused(task_id) or task['status'] not in ('working', 'checking', 'verifying'):
        if not store.paused(task_id) and not draft:
            tell(store, task, session, runner)           # the review it waited for decided: say so where it waits
        return 'settled'
    from .manager import diagnose
    if diagnose(task)['reason'] == 'waiting_for_user':
        return 'input_required'  # a question the user already answered is stale, not a reason to stop supervising
    terminal, reason = wake.resolve(store, session=session)
    if not terminal:
        return reason
    if task['data'].get('verification_pending'):
        if task['data'].get('requirements_pending'):
            try:
                task = attach.reconcile_verification(store, task_id)
            except RuntimeError:
                return 'reviewing'
        if task['data'].get('verification_pending'):
            from .recovery import ensure_worker
            if not store.locked('worker'):
                ensure_worker(store, idle_exit=90)
            return attach.verification_progress(store, task)['state']
    if task['status'] in ('checking', 'verifying'):
        return 'reviewing'
    if not needs_work(task):
        return 'no_work'
    from .blocked import session_blocked
    if session_blocked(store, session):
        return 'tools_blocked'                           # every call there is refused: a continuation only repeats it
    if answer_waits(task, session):
        # The last answer asks the user: their reply decides. Nothing is typed over it, neither the continuation line
        # (measured in a real session: typed twice over "… 추가할까요?") nor a handoff, whose reply carries it.
        return 'awaiting_answer'
    handing_off = handoff_continues(store, task)
    if handoff_pending(task) and not handing_off:
        return 'awaiting_handoff'
    if draft and not handing_off:
        return 'no_handoff'
    ready = ('empty', 'typing') if draft else ('empty',)
    mark = task['data'].get('supervision', {}).get(session, {})
    stop_at = _stop_at(store, task_id, session, mark)
    if not stop_at or mark.get('sent_for') == stop_at:
        return 'awaiting_stop'
    if mark.get('turn_open') and stop_at == mark.get('stop_at'):
        return 'host_turn_active'                        # the Stop hook sent the turn back: it is still running
    phase = store.db.execute('SELECT state,at FROM terminals WHERE session=?', (session,)).fetchone()
    if not phase or phase['state'] != 'idle' or phase['at'] > stop_at:
        return 'host_turn_active'
    if handing_off and reading_left(task, session, stop_at) > 0:
        return 'reading'                                 # the answer stays on screen a while; typing still cancels it
    if continuity.spoken_turn(store.home):
        return 'dictating'                               # Orbit listens: the words are typed where the keyboard is
    recorded = terminal
    code, screen = runner(wake.screen_command(terminal))
    if code != 0:
        found = locate(terminal, task_id, runner)        # the pane its hooks named is gone (see locate)
        if found:
            terminal = found
            code, screen = runner(wake.screen_command(terminal))
    state = wake.read_state(screen) if code == 0 else 'unreadable'
    if state not in ready:
        return state
    if mode(store) != 'auto':
        if not draft:                                    # asked every two minutes for a draft: once is enough
            runner(wake.notify_command(terminal, 'Orbit: unfinished work is waiting; automatic continuation is disabled.'))
        return 'notify_only'
    from . import machine
    if machine.wake_blocked(store.home):
        return 'machine_busy'                            # critical pressure or a nearly full disk: look again later
    permitted, gap = wake.allowed(store.home, terminal['target'])
    if not permitted or gap:
        return 'throttled'
    # Re-read the binding, goal and input immediately before sending. Never clear input.
    with store.lock('task:' + task_id):
        latest = store.get(task_id)
        current = latest['data'].setdefault('supervision', {}).setdefault(session, {})
        if not needs_work(latest) or _stop_at(store, task_id, session, current) != stop_at or current.get('sent_for') == stop_at:
            return 'changed'
        if wake.resolve(store, session=session)[0] != recorded:
            return 'replaced'
        phase = store.db.execute('SELECT state,at FROM terminals WHERE session=?', (session,)).fetchone()
        if not phase or phase['state'] != 'idle' or phase['at'] > stop_at:
            return 'host_turn_active'
        code, screen = runner(wake.screen_command(terminal))
        if code or wake.read_state(screen) not in ready or continuity.spoken_turn(store.home):
            return 'input_changed'
        if handing_off:
            # Past the handoff point the continuation runs in a fresh context: same checks, a handoff instead of a line.
            if not handoff_continues(store, latest):
                return 'changed'
            current.update(stop_at=stop_at, sent_for=stop_at, turn_open=False)
            started = continuity.continue_in_fresh_context(store, latest, session, latest['data'].get('host'), terminal,
                                                           by_mod=draft)
            if started:
                wake.record_wake(store.home, terminal['target'])
            return 'handed_off' if started else 'awaiting_handoff'
        # Persist before sending: a crash after Enter cannot submit the same continuation twice.
        current.update(stop_at=stop_at, sent_for=stop_at, turn_open=False)
        store.save(latest, latest['status'], 'continuation_attempted',
                   dict({'session': session, 'layer': 'control'},
                        **({'located': terminal['target'], 'named': recorded['target']} if terminal != recorded else {})))
        if runner(typist.command(terminal, text=RESUME_LINE))[0]:
            return 'send_failed'
        wake.record_wake(store.home, terminal['target'])
    return press_continuation(store, task_id, session, terminal, runner, sleep)


def hand_off_with_draft(store, session, runner=None):
    """The mod says the user's draft has stood unchanged for its two minutes: start the handoff that waits for it, if one
    does and nothing else holds it back (the same checks as every supervisor's look; the user's voice too). The mod
    then clears, and the draft stands in the fresh session's input as they left it, unsent. Returns (task id, '') or
    (None, why)."""
    from . import continuity
    binding = store.session_task(session) if session else None
    if not binding or not binding.get('task_id') or binding.get('ended'):
        return None, 'the session has no task'
    if not continuity.mod_present(store, session):
        return None, 'the mod is not in use here'
    if not handoff_pending(store.get(binding['task_id'])):
        return None, 'no_handoff'
    try:
        outcome = tick(store, binding['task_id'], session, runner, draft=True)
    except RuntimeError:
        outcome = 'task_busy'
    return (binding['task_id'], '') if outcome == 'handed_off' else (None, outcome)


NOT_SENT = 'Orbit: the continuation line is still in your input; press Enter to send it.'


def press_continuation(store, task_id, session, terminal, runner, sleep=time.sleep, by='supervisor'):
    """Send the continuation line typed a moment ago (wake.press_enter), outside the task lock: the prompt hook that
    the sent line runs takes that lock. 'continued' only when the line left the input.

    Measured 2026-11-26 15:32 (Codex 0.166): the line was typed and Enter pressed at once; Codex took it as a paste
    and kept it in the input, the ledger said continued, and the session sat idle until the user pressed Enter."""
    from . import wake
    outcome, _ = wake.press_enter(terminal, RESUME_LINE, runner, sleep)
    if outcome == 'submitted':
        return 'continued'
    if outcome == 'typing_failed':
        return 'send_failed'
    runner(wake.notify_command(terminal, NOT_SENT))      # the line stays: it is the user's to send or erase
    with store.db:
        store._event(task_id, 'continuation_not_submitted', {'session': session, 'by': by,
                     'target': terminal['target'], 'layer': 'control'})
    return 'not_submitted'


def ensure(store, task, session):
    if not session or task['status'] not in ('working', 'checking', 'verifying'):
        return
    from . import manager, wake
    paused = store.paused(task['id'])
    if (not manager.diagnose(task, paused=paused, handoff=handoff_pending(task))['supervise']
            and (paused or not handoff_continues(store, task))):
        return  # waiting for the user, a draft, a handoff nobody can start: nothing to resume, so no supervisor
    terminal, reason = wake.resolve(store, session=session)
    if not terminal:
        with store.db:
            store._event(task['id'], 'supervision_unavailable', {'session': session, 'reason': reason, 'layer': 'control'})
        return
    key = 'supervisor:' + task['id'] + ':' + session
    if store.locked(key):
        return
    env = dict(os.environ)
    root = str(Path(__file__).resolve().parent.parent)
    env['PYTHONPATH'] = root + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    # A background process, in cmux as in tmux: no terminal of its own. It used to open an "Orbit supervisor"
    # cmux workspace per task, on the belief that cmux refuses orphaned processes. Measured 2026-11-05 with
    # the default socket mode: a detached process re-parented to launchd (ppid 1) read the pane 5 s and
    # 70 s later (exit 0), as the detached typist and waker always have. The workspaces were the cost: 28
    # opened for 9 tasks in two and a half hours, unexplained, the kind a user closes on sight.
    with (store.home / 'supervision.log').open('ab') as log:
        process = subprocess.Popen([sys.executable, '-m', 'harness.supervision', str(store.home), task['id'], session],
                                   cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   start_new_session=True)
    with store.db:
        store._event(task['id'], 'supervision_launch', {'session': session, 'transport': 'detached',
                     'terminal': terminal['kind'], 'layer': 'control',
                     'pid': process.pid if isinstance(process.pid, int) else None})


IDLE_EXIT = 15 * 60     # seconds one unchanged outcome may last before the supervisor leaves
REVIEW_WAIT = 60 * 60   # a running review may take longer (seen: 864 s); its verdict can need a resume
REVIEW_OUTCOMES = {'reviewing', 'queued', 'checking', 'verifying', 'task_busy'}


def main(home, task_id, session, close_workspace=False, sleep=time.sleep, clock=time.monotonic):
    """Watch one session's task until there is nothing left to do for it.

    Every Stop hook starts a supervisor again when one is needed, so leaving costs nothing: one stays only
    while a stop it could continue may still come. Observed 2026-11-05: two supervisors had polled for
    16 hours, one on 'no_work', one on 'awaiting_stop' for a Codex session idle since the day before
    (Codex reports no SessionEnd)."""
    from .store import Store
    store = Store(home)
    last, since = None, clock()
    terminal_outcomes = {'disabled', 'settled', 'input_required', 'session_ended', 'no_terminal',
                         'unknown_session', 'replaced', 'notify_only', 'send_failed', 'no_work',
                         'not_submitted',     # the line sits in the input; its Enter, by the user, starts the turn
                         'handed_off',        # the fresh session's own Stop starts its supervisor
                         'awaiting_answer'}   # the user's reply starts the next turn (and the handoff) itself
    try:
        with store.lock('supervisor:' + task_id + ':' + session):
            while True:
                try:
                    outcome = tick(store, task_id, session)
                except RuntimeError:
                    outcome = 'task_busy'
                if outcome != last:
                    with store.db:
                        store._event(task_id, 'supervision_observed', {'session': session, 'outcome': outcome, 'layer': 'control'})
                    last, since = outcome, clock()
                if outcome in terminal_outcomes:
                    return
                if clock() - since >= (REVIEW_WAIT if outcome in REVIEW_OUTCOMES else IDLE_EXIT):
                    with store.db:
                        store._event(task_id, 'supervision_observed', {'session': session, 'outcome': 'idle_exit',
                                     'after': outcome, 'layer': 'control'})
                    return                               # the next Stop starts a supervisor again if one is needed
                sleep(POLL)
    except RuntimeError:
        return
    finally:
        store.close()
        if close_workspace and os.environ.get('CMUX_WORKSPACE_ID'):
            cli = os.environ.get('CMUX_BUNDLED_CLI_PATH') or '/Applications/cmux.app/Contents/Resources/bin/cmux'
            subprocess.run([cli, 'close-workspace', '--workspace', os.environ['CMUX_WORKSPACE_ID']],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)


if __name__ == '__main__':
    main(*sys.argv[1:])
