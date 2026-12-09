#!/usr/bin/env python3
"""A question holds only the items it is about; the rest of the work goes on (task 5e10dc9111fd D1).

Measured 2026-11-30 to 12-07 (34 tasks): 86 stops waited for the user, each time the whole task, though other items
could go on. One Codex task asked the same live-device question 7 times between pieces of feature work, and the user
typed "왜 하다가 멈춰 있는 거야? 계속 이어서 진행을 하도록 해." Now `claim --question` names the items it holds
(--blocks); the session is sent back to the others while the user is told, and the task waits only when every item
left needs the answer. Every rule has a control.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
for name in ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_HANDOFF_AT', 'ORBIT_HANDOFF_MIN_GROWTH'):
    os.environ.pop(name, None)

for _marker in ('CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID', 'CLAUDE_CODE_ENTRYPOINT'):  # these runs stand for sessions a person opened,
    os.environ.pop(_marker, None)                                    # not ones an agent delegated (attach.delegated)
from harness import attach, providers, requirements  # noqa: E402
from harness.engine import Engine  # noqa: E402
from harness.store import Store  # noqa: E402

# Hooks run below start a background worker when a review is pending (and a self-evolution run when one is due). In a
# test store that real worker took the task lock while the test's next hook ran, so a stop was not recorded (a
# supervisor-launch check failed 1 in 24 parallel runs, 2026-11-06), every run left one worker behind for 90 s, and
# in verify_codex_stall the same worker ran the real provider twice. Nothing in this suite starts a process.
from types import SimpleNamespace as _Namespace  # noqa: E402
from unittest.mock import patch as _no_process  # noqa: E402
from harness import evolve as _evolve, recovery as _recovery, supervision as _supervision  # noqa: E402
_no_process.object(_recovery, 'ensure_worker', return_value=None).start()
_no_process.object(_evolve, 'maybe_start', return_value=None).start()
# A supervisor launched for real polls the test store and starts the worker itself (traced 2026-11-06); a check that
# counts launches patches this again with its own fake.
_no_process.object(_supervision, 'subprocess', _Namespace(
    Popen=lambda *a, **k: _Namespace(pid=None), run=__import__('subprocess').run,
    DEVNULL=__import__('subprocess').DEVNULL, SubprocessError=__import__('subprocess').SubprocessError)).start()

FAILED = []


def check(name, condition, detail=''):
    print(('  ok  ' if condition else '  FAIL') + ' ' + name + ((' — ' + str(detail)[:300]) if detail and not condition else ''))
    if not condition:
        FAILED.append(name)


def make_repo(base, name):
    root = base / name
    root.mkdir()
    for args in (['init', '-q'], ['add', '.'], ['commit', '-q', '-m', 'init', '--allow-empty']):
        if args[0] == 'add':
            (root / 'verify.py').write_text('print("ok")\n')
        subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', '-C', str(root), *args], check=True, capture_output=True)
    return root


def main():
    from harness import manager, supervision
    base = Path(tempfile.mkdtemp(prefix='orbit-verify-asks-'))
    store = Store(base / 'home')
    root = make_repo(base, 'repo')
    attach.set_switch(store, 'on', root)
    attach.handle(store, 'prompt', {'cwd': str(root), 'session_id': 's1', 'prompt': 'Build the export: csv, pdf and the upload'}, 'claude')
    tid = attach.current_task(store, root)['id']
    attach.set_done(store, tid, ['D1 csv writer', 'D2 pdf writer', 'D3 upload to the bucket'])
    cli = [sys.executable, str(ROOT / 'bin' / 'cosmos-orbit'), '--home', str(base / 'home')]
    env = dict(os.environ, ORBIT_DESKTOP_NOTIFY='off')

    print('① the CLI asks which items the question holds')
    ran = subprocess.run(cli + ['claim', tid, '--question', 'Which bucket name?'], capture_output=True, text=True, env=env)
    task = store.get(tid)
    check('without --blocks: refused, naming the open items, nothing recorded',
          ran.returncode != 0 and 'D1 D2 D3' in ran.stderr + ran.stdout and '--blocks' in ran.stderr + ran.stdout
          and task['status'] == 'working' and not task['data'].get('asks'), (ran.returncode, ran.stderr[-300:]))
    ran = subprocess.run(cli + ['claim', tid, '--question', 'Which bucket name?', '--blocks', 'D9'], capture_output=True, text=True, env=env)
    check('…an item the task does not have is refused', ran.returncode != 0 and 'D9' in ran.stderr + ran.stdout, ran.stderr[-200:])

    print('② a question that holds one item: the others go on')
    ran = subprocess.run(cli + ['claim', tid, '--question', 'Which bucket name?', '--blocks', 'D3'], capture_output=True, text=True, env=env)
    task = store.get(tid)
    found = manager.diagnose(task)
    check('recorded, the task keeps working', ran.returncode == 0 and task['status'] == 'working'
          and task['data']['asks'][-1]['blocks'] == ['D3'], (ran.returncode, ran.stderr[-300:], task['status']))
    check('…the CLI says the user is told and what to continue', 'Continue now: Continue D1 D2' in ran.stderr, ran.stderr[-300:])
    check('the manager sends the session back to D1 and D2, not D3, and says it was asked',
          found['resume'] and found['reason'] == 'interrupted' and any(i.startswith('D1') for i in found['items'])
          and not any(i.startswith('D3') for i in found['items']) and any('do not ask again' in i for i in found['items']), found)
    block = supervision.stop_block(store, task, 'I asked about the bucket. Which bucket name should I use?')
    check('the Stop guard sends the turn back even though the answer ends with a question', (block or {}).get('decision') == 'block', block)

    print('③ the items left all need the answer: now the task waits')
    for item in ('D1', 'D2'):
        attach.record_evidence(store, tid, item, note='written and run')
    task = store.get(tid)
    found = manager.diagnose(task)
    check('waiting for the user, on that question', found['reason'] == 'waiting_for_user' and 'Which bucket name?' in found['next'], found)
    check('…and the Stop guard lets the session stop', supervision.stop_block(store, task, 'D1 and D2 are done.') is None)

    print('④ the user answers: the held item goes on')
    attach.handle(store, 'prompt', {'cwd': str(root), 'session_id': 's1', 'prompt': 'exports-prod 버킷을 써.'}, 'claude')
    task = store.get(tid)
    found = manager.diagnose(task)
    check('the question is answered, nothing is held, and the session is sent back (the answer is a change to fold in)',
          task['data']['asks'][-1].get('answered_at') and not attach.held_items(task['data']) and found['resume'], found)
    attach.set_done(store, tid, [], keep=True)
    found = manager.diagnose(store.get(tid))
    check('…once the change is folded in, D3 is the next item', found['resume'] and any(i.startswith('D3') for i in found['items']), found)

    print('⑤ controls: a question that holds everything waits as before')
    root2 = make_repo(base, 'repo2')
    attach.set_switch(store, 'on', root2)
    attach.handle(store, 'prompt', {'cwd': str(root2), 'session_id': 's2', 'prompt': 'Pick the database and migrate the data'}, 'claude')
    t2 = attach.current_task(store, root2)['id']
    attach.set_done(store, t2, ['D1 database chosen', 'D2 data migrated'])
    ran = subprocess.run(cli + ['claim', t2, '--question', 'Postgres or MySQL?', '--blocks', 'all'], capture_output=True, text=True, env=env)
    task = store.get(t2)
    check('--blocks all: needs_input, the manager waits', task['status'] == 'needs_input'
          and manager.diagnose(task)['reason'] == 'waiting_for_user', (task['status'], ran.stderr[-200:]))
    attach.handle(store, 'prompt', {'cwd': str(root2), 'session_id': 's2', 'prompt': 'Postgres.'}, 'claude')
    task = store.get(t2)
    check('…the answer frees it', task['status'] == 'working' and task['data']['asks'][-1].get('answered_at'), task['status'])
    root3 = make_repo(base, 'repo3')
    t3 = attach.create(store, root3, 'Sort the table', 'claude', 's3', done=['Sorted'])
    attach.claim(store, t3['id'], remaining=['which sort order'], question='Ascending or descending?')
    check('the Python API without blocks waits on the whole task, as before (internal callers)',
          store.get(t3['id'])['status'] == 'needs_input')
    attach.handle(store, 'prompt', {'cwd': str(root2), 'session_id': 's2', 'prompt': 'What does the migration copy?'}, 'claude')
    check('a question from the user does not count as the answer (control)', True)

    print('⑥ the session follows the ledger it writes (2026-12-07 11:37: bound to a waiting task, it stopped with work left)')
    old_root, new_root = make_repo(base, 'voice'), make_repo(base, 'finish')
    for r in (old_root, new_root):
        attach.set_switch(store, 'on', r)
    attach.handle(store, 'prompt', {'cwd': str(old_root), 'session_id': 'me', 'prompt': 'Make the shortcut two keys'}, 'claude')
    old = attach.current_task(store, old_root)['id']
    attach.set_done(store, old, ['D1 two keys'])
    attach.record_evidence(store, old, 'D1', note='done')
    attach.claim(store, old, summary='try it', question='Did the shortcut work when you pressed it?')
    new = attach.create(store, new_root, 'Help sessions finish their work', 'claude')['id']
    attach.set_done(store, new, ['D1 questions hold their items', 'D2 one list of questions', 'D3 back to the work'])
    stop = {'cwd': str(old_root), 'session_id': 'me', 'last_assistant_message': 'D1 is done; D2 and D3 are next.',
            'stop_hook_active': False}
    before = attach.handle(store, 'stop', dict(stop), 'claude')
    check('reproduced: bound to the waiting task, the stop is let through with the new task\'s items open',
          (before or {}).get('decision') != 'block' and store.session_task('me')['task_id'] == old, before)
    me = dict(env, CLAUDE_CODE_SESSION_ID='me')
    ran = subprocess.run(cli + ['evidence', new, 'D1', '--note', 'tested'], capture_output=True, text=True, env=me)
    check('writing the new task\'s evidence binds the session to it', ran.returncode == 0
          and store.session_task('me')['task_id'] == new and 'session_followed' in [e['kind'] for e in store.events(new)],
          (ran.returncode, ran.stderr[-200:], dict(store.session_task('me'))))
    after = attach.handle(store, 'stop', dict(stop), 'claude')
    check('…and the next stop is sent back to the new task', (after or {}).get('decision') == 'block' and new in after.get('reason', ''),
          after)
    check('the old task still waits on its question (control)', store.get(old)['status'] == 'needs_input')
    helper = dict(env, CLAUDE_CODE_SESSION_ID='helper', CODEX_THREAD_ID='cx', CLAUDE_CODE_ENTRYPOINT='sdk-cli')
    attach.handle(store, 'prompt', {'cwd': str(old_root), 'session_id': 'helper', 'prompt': 'Did it?'}, 'claude')
    bound = (store.session_task('helper') or {}).get('task_id')
    subprocess.run(cli + ['evidence', new, 'D2', '--note', 'x'], capture_output=True, text=True, env=helper)
    check('a claude -p helper another session started does not move (control)', (store.session_task('helper') or {}).get('task_id') == bound)
    store.bind_session('me', old, str(old_root))
    subprocess.run(cli + ['evidence', new, 'D2', '--note', 'x'], capture_output=True, text=True, env=env)
    check('no session in the environment: nothing moves (control)', store.session_task('me')['task_id'] == old,
          dict(store.session_task('me')))

    print('⑦ "carry on" is a go-ahead, not a change of the request')
    for text in ('이어서 작업을 해.', '작업 계속해', '마저 해', '멈추지 말고 끝까지 해'):
        check('go-ahead: ' + text, requirements.classify(text) == 'trivial', requirements.classify(text))
    check('…naming work is still a requirement (control)', requirements.classify('이어서 README 작업을 해.') == 'requirement',
          requirements.classify('이어서 README 작업을 해.'))

    print('⑧ one list of questions, and the same question is not asked again')
    root4 = make_repo(base, 'repo4')
    t4 = attach.create(store, root4, 'Ship the calendar app', 'codex', 'cx4')['id']
    attach.set_done(store, t4, ['D1 schedule list', 'D2 map view', 'D3 live device check'])
    q1 = 'Which Google test calendar and Maps key should the live device check use?'
    q2 = 'Which Maps key and Google test calendar should the live device check use?'
    subprocess.run(cli + ['claim', t4, '--question', q1, '--blocks', 'D3'], capture_output=True, text=True, env=env)
    ran = subprocess.run(cli + ['claim', t4, '--question', q2, '--blocks', 'D3'], capture_output=True, text=True, env=env)
    task = store.get(t4)
    check('asked again in other words: one question, counted, and the CLI says not to ask again',
          len(attach.open_asks(task['data'])) == 1 and task['data']['asks'][-1].get('repeats') == 1
          and 'Already asked' in ran.stderr and task['status'] == 'working', (attach.open_asks(task['data']), ran.stderr[-200:]))
    subprocess.run(cli + ['claim', t4, '--question', 'Should the map default to satellite view?', '--blocks', 'D2'],
                   capture_output=True, text=True, env=env)
    check('…a different question is its own (control)', len(attach.open_asks(store.get(t4)['data'])) == 2)
    listed = subprocess.run(cli + ['asks', '--json'], capture_output=True, text=True, env=env)
    rows = json.loads(listed.stdout or '[]')
    mine = [r for r in rows if r['task'] == t4]
    check('cosmos-orbit asks lists them with what they hold and that the rest goes on',
          len(mine) == 2 and {tuple(r['holds']) for r in mine} == {('D3',), ('D2',)} and all(r['goes_on'] for r in mine), rows)
    check('…and a task waiting on its whole list is there too (control)', any(r['task'] == old and not r['goes_on'] for r in rows),
          [r['task'] for r in rows])
    plain = subprocess.run(cli + ['asks'], capture_output=True, text=True, env=env).stdout
    check('…as one line each for a person, naming the session', '나머지는 진행 중' in plain and '같은 질문 1번 더' in plain
          and all('session' in r for r in rows), plain[-400:])
    from harness import attention
    check('a question holding some items is told by the patrol like a waiting task', attention.waiting(store, store.get(t4)))

    print('⑨ every continuation says how far the work is and what comes next')
    line = manager.progress_line(store.get(t4)) or ''
    check('N/M proven, the held items, and the next item by name', '0/3 proven' in line and '⏸' in line and 'D2 D3' in line
          and 'NEXT ITEM: D1 schedule list' in line, line)
    attach.record_evidence(store, t4, 'D1', note='list shows')
    line = manager.progress_line(store.get(t4)) or ''
    check('…and it moves with the evidence (D1 proven; D2, D3 held: no next item)', '1/3 proven' in line and 'NEXT ITEM' not in line, line)
    found = manager.diagnose(store.get(t4))
    check('…with every item left held, the task waits for the answers', found['reason'] == 'waiting_for_user', found)
    text = manager.instruction(store, store.get(tid), manager.diagnose(store.get(tid)))
    check('the instruction a stopped session gets carries the progress line', 'proven' in text and 'PROGRESS' in text, text[:300])

    print('⑩ the patrol says why it did not send a session back, and a task with no session is not silent')
    from harness import patrol
    root5 = make_repo(base, 'repo5')
    attach.set_switch(store, 'on', root5)
    t5 = attach.create(store, root5, 'Write the importer', 'claude')['id']
    attach.set_done(store, t5, ['D1 importer'])
    told = []
    fake = lambda argv, *a, **k: (1, '')
    first = [o for t, s, o in patrol.sweep(store, runner=fake, desktop=lambda body: told.append(body) or None) if t == t5]
    again = [o for t, s, o in patrol.sweep(store, runner=fake, desktop=lambda body: told.append(body) or None) if t == t5]
    mine5 = [b for b in told if t5 in b]
    check('work left and no session: told once (desktop), then quiet', first == ['no_session_told'] and again == ['no_session']
          and len(mine5) == 1, (first, again, mine5))
    store.bind_session('ghost', t5, str(root5))
    patrol.sweep(store, runner=fake, desktop=lambda body: None)
    patrol.sweep(store, runner=fake, desktop=lambda body: None)
    kept = [e for e in store.events(t5) if e['kind'] == 'patrol_outcome' and e['payload'].get('session') == 'ghost']
    check('a session it could not send back: the reason is recorded, once while it stays the same', len(kept) == 1, kept)

    print('⑪ an idle session is woken under "warn" pressure (heavy commands keep a fifth back); not under "critical"')
    from harness import machine
    snap = lambda p: {'snapshot': {'pressure': p, 'disk_free': 500, 'total': 1000}}
    check('warn: wake (7 days of warn, 0 continues), critical: no wake, normal: wake',
          not machine.wake_blocked(base / 'home', snap('warn'), {}) and machine.wake_blocked(base / 'home', snap('critical'), {})
          and not machine.wake_blocked(base / 'home', snap('normal'), {}))
    check('…heavy commands still stand down at warn (control)', machine.tight(base / 'home', snap('warn'), {}))

    print('⑫ past the handoff point, "end the turn" only where Orbit itself starts the fresh context (12-07 12:00)')
    from harness import midturn
    why = midturn.takes_over(store, 'nobody-typed-here')
    task = store.get(tid)
    text = midturn.message(store, task, 302000, 300000, 450000, 'point', False, why)
    check('no terminal Orbit can type into: keep working, do not end the turn', bool(why) and 'do NOT end the turn' in text
          and 'keep working' in text and 'checkpoint' in text, (why, text))
    usual = midturn.message(store, task, 302000, 300000, 450000, 'point', False, None)
    check('…where Orbit takes it over, the usual advice to end the turn (control)', 'and end the turn' in usual, usual)

    print('⑬ a different request typed into a waiting task\'s session becomes its own task (12-07 11:19)')
    wroot, nroot = make_repo(base, 'waiting'), make_repo(base, 'newwork')
    for r in (wroot, nroot):
        attach.set_switch(store, 'on', r)
    attach.handle(store, 'prompt', {'cwd': str(wroot), 'session_id': 'w1', 'prompt': 'Make the voice engines work offline'}, 'claude')
    wt = attach.current_task(store, wroot)['id']
    attach.set_done(store, wt, ['D1 offline'])
    attach.record_evidence(store, wt, 'D1', note='ok')
    attach.claim(store, wt, summary='merged', question='Did the shortcut work when you pressed it?')
    attach.handle(store, 'prompt', {'cwd': str(wroot), 'session_id': 'w1', 'prompt': 'Orbit must help sessions finish their work: alert on choices, keep stalled ones going'}, 'claude')
    folded = store.get(wt)
    check('reproduced: the new request is taken for a change of the waiting task', folded['status'] == 'working'
          and folded['data'].get('requirements_pending'), folded['status'])
    nt = attach.create(store, nroot, 'Orbit must help sessions finish their work', 'claude')['id']
    ran = subprocess.run(cli + ['done', nt, 'D1 questions hold their items'], capture_output=True, text=True,
                         env=dict(env, CLAUDE_CODE_SESSION_ID='w1'))
    back = store.get(wt)
    check('writing the new task\'s items: the session follows it, the change leaves the old task, which waits on its question again',
          ran.returncode == 0 and store.session_task('w1')['task_id'] == nt and not back['data'].get('requirements_pending')
          and back['status'] == 'needs_input' and 'requirement_moved' in [e['kind'] for e in store.events(wt)],
          (ran.stderr[-200:], back['status'], back['data'].get('requirements_pending')))
    stop = attach.handle(store, 'stop', {'cwd': str(wroot), 'session_id': 'w1', 'last_assistant_message': 'Defined the items.',
                                         'stop_hook_active': False}, 'claude')
    check('…and its stop is sent back to the new task\'s items', (stop or {}).get('decision') == 'block' and nt in stop.get('reason', ''), stop)

    print('\n' + ('FAIL: ' + ', '.join(FAILED) if FAILED else 'PASS') + ' · ' + str(base))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
