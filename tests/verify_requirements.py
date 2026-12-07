#!/usr/bin/env python3
"""Model-free check that a changed request always revises the result and verification goals.

Covers the attached entrance (classification, short notice, claim gate, one Stop request, --add/--keep/--check,
user-fixed items, prompts queued while busy, a change arriving during the review) and the unattended loop
(a correction marks the definitions stale and the executor's revision is adopted). Every rule has a control.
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

for _marker in ('CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID'):  # these runs stand for sessions a person opened,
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


def kinds(store, task_id):
    return [r['kind'] for r in store.events(task_id)]


class FakeReviewer:
    verdict = None
    prompts = []
    during = None  # a callable run while the review holds the task lock

    def __init__(self, name, home, model=None, timeout=None):
        self.name, self.home = name, Path(home)

    def call(self, task_id, prompt, schema, session=None, workspace=None, lease_fds=()):
        FakeReviewer.prompts.append(prompt)
        if FakeReviewer.during:
            FakeReviewer.during()
        log = self.home / 'runs' / task_id / 'review.events.jsonl'
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps({'type': 'item.completed', 'item': {'id': 'r', 'type': 'command_execution', 'command': 'cat', 'exit_code': 0}}) + '\n')
        return json.loads(json.dumps(FakeReviewer.verdict)), {
            'call_id': 'r%d' % len(FakeReviewer.prompts), 'session': 'rev', 'provider': self.name, 'requested_model': None,
            'reported_models': ['fake'], 'context': {'tokens': 1, 'source': 'fake', 'window': None}, 'seconds': 0.1,
            'usage': {}, 'log': str(log), 'invocation': ''}


def all_met(task):
    return {'items': [{'id': d['id'], 'status': 'met', 'evidence': ['observed']} for d in task['data']['done']],
            'extra': [], 'missing': [], 'fix': [], 'question': ''}


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-verify-requirements-'))
    store = Store(base / 'home')
    engine = Engine(store)

    print('① classification: a question or a go-ahead does not change what must be delivered')
    for text in ('계속', '진행해', 'ok', 'continue', 'ㅇㅋ', '이어서 진행해.'):
        check('trivial: ' + text, requirements.classify(text) == 'trivial')
    for text in ('명령언ㄴ 어떻게 돼?', 'what are the commands?'):
        check('question: ' + text, requirements.classify(text) == 'question')
    for text in ('고쳐서 반영해줘', 'Also support CSV export', '그런 요구가 있을때마다 결과 목표와 검증 목표를 업데이트 해야 합니다.'):
        check('requirement: ' + text, requirements.classify(text) == 'requirement')
    # found by the independent review of this very feature: requests phrased as questions, and short refusals
    for text in ('CSV 내보내기도 추가해줄 수 있어?', 'Can you also add CSV export?', '이것도 지원해줄래?', 'Could you handle tabs too?'):
        check('request phrased as a question → requirement: ' + text, requirements.classify(text) == 'requirement')
    for text in ('안돼', 'no', '아니'):
        check('short refusal → requirement: ' + text, requirements.classify(text) == 'requirement')
    # found by the second independent review: go-aheads with punctuation, spacing or politeness endings
    for text in ('좋아, 계속해', 'ok, continue', '계속 해', '네 진행해주세요', '진행 부탁해', 'go ahead', 'sounds good', 'lgtm', 'Yes, please.'):
        check('go-ahead variant → trivial: ' + text, requirements.classify(text) == 'trivial')
    for text in ('계속해서 CSV도 추가해', 'ok, but also handle tabs', '좋아, 근데 음수는 막아줘'):
        check('a go-ahead plus a change stays a requirement (control): ' + text, requirements.classify(text) == 'requirement')
    # found by the third independent review: other request endings
    for text in ('음수는 막아줘?', '보여줘?', '내보내줘?', '합계도 표시할 수 있을까?', 'PDF export too?', 'What about tabs?'):
        check('request ending in a question mark → requirement: ' + text, requirements.classify(text) == 'requirement')
    for text in ('How are totals rounded?', '왜 실패했어?'):
        check('information question stays a question (control): ' + text, requirements.classify(text) == 'question')
    # found by the fourth independent review: scope added with no request verb at all
    for text in ('PDF도?', '탭도 되나요?', '모바일도 가능해?', '이미지도?', 'PDF는요?', 'And PDF?', 'and tabs?'):
        check('scope added without a request verb → requirement: ' + text, requirements.classify(text) == 'requirement')
    for text in ('Is negative input rejected?', '어느 정도 걸려?', '속도?', '해상도는 얼마야?', 'And how are totals rounded?',
                 'And is it fast?', '이건 왜 이래?'):
        check('information question stays a question (control): ' + text, requirements.classify(text) == 'question')
    # found by the fifth independent review: the same "what about X?" without the polite 요
    for text in ('배포 작업은?', 'PDF는?', '엑셀은?', '다크 모드는?', '모바일은?', '그리고 다크 모드는요?'):
        check('"what about X?" with a bare 은/는 → requirement: ' + text, requirements.classify(text) == 'requirement')
    for text in ('다음의 작업은?', '남은 업무는?', '다음 단계는?', '결과는?', '속도는?', '이유는?', '테스트 결과는요?', '지금 체크아웃된 브랜치 이름은?', '왜 실패했는지 원인은?'):
        check('information question stays a question (control): ' + text, requirements.classify(text) == 'question')

    # several sentences ending in a question: the final question is what is asked; the statements are context
    context = '빌드 캐시가 디스크를 많이 써.\n그래서 이런 통계를 확인할 수 있어.\n\n'
    for text in (context + '이 문제를 줄일 방법이 있을까? 어떻게 생각해?',
                 'The cache uses a lot of disk. The report shows where it goes. What do you think?'):
        check('context statements, then an opinion question → question: ' + text[-16:], requirements.classify(text) == 'question',
              requirements.classify(text))
    for text in (context + '이 문제를 줄여 줄 수 있어?',          # the final question is an ask (control)
                 'README 수정해 줘. 가능해?',                     # an order in the context still counts (control)
                 'Logs show the hook failed. Can you check why? What do you think?'):
        check('…but an ask anywhere stays a requirement (control): ' + text[-16:], requirements.classify(text) == 'requirement',
              requirements.classify(text))
    check('…and a statement naming work goes to the executor: unsure',
          requirements.classify('README 업데이트가 필요해. 어떻게 생각해?') == 'unsure')
    check('a single sentence is judged as before: "확인할 수 있어?" is an ask (control)',
          requirements.classify('이 통계를 확인할 수 있어?') == 'requirement')

    for text in ('<task-notification>\n<task-id>b1</task-id>\n<summary>Monitor event</summary>\n</task-notification>',
                 '<system-reminder>x</system-reminder>', '<local-command-caveat>x</local-command-caveat>', '<command-name>/model</command-name>'):
        check('system: ' + text[:24].replace('\n', ' '), requirements.classify(text) == 'system')
    # Codex Desktop's own requests (2026-12-03..07: 6 tasks opened for them), with their real openings
    suggested = ('This is an app-generated request for a suggested next user message. The user did not write this message.\n\n'
                 'Your suggestion will appear in the user\'s empty message composer.')
    overview = ('# Overview\n\nGenerate 0 to 3 hyperpersonalized suggestions for what this user can do with Codex in this local '
                'project: /tmp/x\n\nGet an understanding of the user\'s intent')
    for text in (suggested, overview):
        check('system: Codex Desktop\'s own request: ' + text[:30].replace('\n', ' '), requirements.classify(text) == 'system',
              requirements.classify(text))
    for text in ('This is an app idea: build a shared calendar for friends.', '# Overview\nWrite the overview section of the README.'):
        check('…the user\'s words that open the same way stay a requirement (control): ' + text[:24],
              requirements.classify(text) == 'requirement', requirements.classify(text))

    print('①-b host notifications never create or change a task')
    root0 = make_repo(base, 'repo-notify')
    attach.set_switch(store, 'on', root0)
    note = '<task-notification>\n<task-id>bgl256s2f</task-id>\n<summary>Background command completed</summary>\n</task-notification>'
    check('notification with no task → silent, no task created', attach.handle(store, 'prompt', {'cwd': str(root0), 'session_id': 'n1', 'prompt': note}, 'claude') is None
          and attach.current_task(store, root0) is None)
    attach.handle(store, 'prompt', {'cwd': str(root0), 'session_id': 'n1', 'prompt': 'Refactor the notifier module into two files'}, 'claude')
    t0 = attach.current_task(store, root0)
    attach.set_done(store, t0['id'], ['two files'])
    attach.handle(store, 'prompt', {'cwd': str(root0), 'session_id': 'n1', 'prompt': note}, 'claude')
    t0 = store.get(t0['id'])
    check('notification during a task → not a requirement, not a prompt', not t0['data'].get('requirements_pending') and len(t0['data']['prompts']) == 1)
    store.enqueue(t0['id'], note, None)
    t0 = attach.drain_inbox(store, t0)
    check('queued notification is consumed and ignored', not store.inbox(t0['id']) and not t0['data'].get('requirements_pending'))
    root_app = make_repo(base, 'repo-app-suggest')
    attach.set_switch(store, 'on', root_app)
    for i, text in enumerate((suggested, overview)):
        attach.handle(store, 'prompt', {'cwd': str(root_app), 'session_id': 'app%d' % i, 'prompt': text}, 'codex')
    check("Codex Desktop's own requests open no task in the folder", attach.current_task(store, root_app) is None)
    attach.handle(store, 'prompt', {'cwd': str(root0), 'session_id': 'n1', 'prompt': suggested}, 'codex')
    t0 = store.get(t0['id'])
    check('…nor change the task a session works on', not t0['data'].get('requirements_pending') and len(t0['data']['prompts']) == 1)

    print('①-c an addition past the item guide is saved, and the executor is told out loud')
    full = attach.create(store, make_repo(base, 'item-limit'), 'Build the report export with tests and docs', 'claude', 'limit')
    attach.set_done(store, full['id'], ['D%d item number %d' % (i, i) for i in range(1, 12)])
    twelve = attach.set_done(store, full['id'], ['D12 twelfth thing'], add=True)
    task = attach.set_done(store, full['id'], ['D13 thirteenth thing'], add=True)   # refused until 2026-11-20
    check('12 items: within the guide, no advice (control)',
          len([d for d in twelve['data']['done'] if d['id'].startswith('D')]) == 12
          and requirements.guide_notice(twelve['data']['done_history'][-1], full['id']) is None, twelve['data']['done_history'][-1])
    kept = [d['id'] for d in store.get(full['id'])['data']['done'] if d['id'].startswith('D')]
    notice = requirements.guide_notice(task['data']['done_history'][-1], full['id']) or ''
    check('13 items: all 13 are saved, and the advice gives the count and says nothing is refused',
          len(kept) == 13 and '13 items still to prove (guide 12)' in notice and 'nothing is refused' in notice, (notice, kept))

    print('①-d a reply is a completion claim only when it says so: not negated, not a status table, not a question')
    claims = getattr(attach, 'claims_completion', lambda m: bool(attach.CLAIM_WORDS.search(m[-1500:])))
    not_claims = [
        # 2026-11-05 11:11, this repository's own session: an answer to the user's question ending in a question
        '| D1~D10 | ✅ 완료 |\n| D11 | ⏳ 남음 |\n\n진행하라고 하시면 재현 검사부터 시작할게요. 진행할까요?',
        # 2026-11-05 11:48, another session (screenshot): the claim words only negated
        '이 Orbit 과제는 하네스 개선 과제입니다. 오늘 한 작업은 이 과제가 아니므로 완료로 주장하지 않습니다. 남은 일을 그대로 기록합니다.',
        '완료로 기록한 건 없어요. 남은 일은 원장에 적었습니다.',
        'The export is not done yet; the CSV writer still fails on empty rows.',
        '| item | state |\n|---|---|\n| tests | ✅ fixed |\nShall I merge it?',
    ]
    real_claims = ['구현했고 검사가 모두 통과했습니다.', '완료했습니다. 다음 단계는 없습니다.', 'All fixed and verified; the PR is merged.',
                   '수정했어요. 완료되었고 문제 없습니다.']
    wrong = [m[:40] for m in not_claims if claims(m)]
    check('not a claim: a question at the end, negated claim words, status tables (the two 11-05 misfires)', not wrong, wrong)
    missed = [m for m in real_claims if not claims(m)]
    check('…a real completion claim is still caught (control)', not missed, missed)

    print('queued verification must yield to changed work')
    queued_root = make_repo(base, 'queued-review')
    queued = attach.create(store, queued_root, 'Implement and deploy the whole feature', 'codex', 'queued', done=['Feature deployed'])
    attach.claim(store, queued['id'], summary='Claim before new work arrived')
    with store.lock('workspace:' + queued['workspace']):
        check('workspace lock is shown as queued, never as a running review',
              attach.verification_progress(store, store.get(queued['id']))['state'] == 'waiting_workspace')
        queued = attach.record_prompt(store, store.get(queued['id']), 'Also verify the installed version', 'queued')
        check('new work clears pending review without waiting for workspace', queued['status'] == 'working'
              and not queued['data']['verification_pending'] and not queued['data']['executor_result']['finished'])
    attach.set_done(store, queued['id'], [], keep=True)
    attach.claim(store, queued['id'])
    queued = attach.set_done(store, queued['id'], ['Installation checked'], add=True)
    check('revised goals invalidate queued completion claim', queued['status'] == 'working'
          and not queued['data']['verification_pending'])
    attach.claim(store, queued['id'])
    queued = store.get(queued['id'])
    requirements.mark_pending(queued['data'], 'Check the deployment outcome', 'prompt')
    store.save(queued, 'checking', 'simulate_old_runtime')
    with store.lock('workspace:' + queued['workspace']):
        queued = attach.run_verification(engine, queued['id'])
    check('old queued claim recovers even while another task owns workspace', queued['status'] == 'working'
          and not queued['data']['verification_pending'])

    print('② attached: a change is recorded, binds the review, and gets one short notice')
    root = make_repo(base, 'repo')
    attach.set_switch(store, 'on', root)
    pay = {'cwd': str(root), 'session_id': 's1'}
    attach.handle(store, 'prompt', dict(pay, prompt='Build an inventory report with totals per item'), 'claude')
    task = attach.current_task(store, root)
    tid = task['id']
    with store.lock('task:' + tid):
        task = store.get(tid)
        task['data']['development']['checks'] = [['python3', 'verify.py']]
        store.save(task, task['status'], 'test_setup', {})
    task = attach.set_done(store, tid, ['Totals per item are printed', 'Empty inventory prints nothing'])
    check('first definitions = rev 1, history initial', task['data']['done_rev'] == 1 and task['data']['done_history'][0]['because'] == 'initial')
    attach.handle(store, 'session-start', dict(pay, source='startup'), 'claude')
    check('go-ahead → no change (control)', attach.handle(store, 'prompt', dict(pay, prompt='계속'), 'claude') is None
          and not store.get(tid)['data'].get('requirements_pending'))
    attach.handle(store, 'prompt', dict(pay, prompt='How are totals rounded?'), 'claude')
    check('question → no change (control)', not store.get(tid)['data'].get('requirements_pending'))
    out = attach.handle(store, 'prompt', dict(pay, prompt='Also support CSV export of the report'), 'claude')
    line = out['hookSpecificOutput']['additionalContext'] if out else ''
    task = store.get(tid)
    check('change recorded: requirement_added, pending, feedback source prompt',
          'requirement_added' in kinds(store, tid) and task['data']['requirements_pending']['text'].startswith('Also support CSV')
          and task['data']['feedback'][-1]['source'] == 'prompt' and task['data']['feedback'][-1]['kind'] == 'requirement')
    check('one short line, not the whole brief again', line.startswith('[orbit] task') and 'REQUIREMENTS CHANGED' in line
          and 'GOAL:' not in line and len(line) < 900, line[:200])

    print('③ the claim gate and one Stop request')
    try:
        attach.claim(store, tid, summary='report done')
        check('finished claim refused while the change is unrevised', False)
    except ValueError as error:
        check('finished claim refused while the change is unrevised', 'done ' + tid in str(error) and '--keep' in str(error))
    partial = attach.claim(store, tid, summary='CSV pending', remaining=['CSV export'])
    check('a partial claim is still allowed (control)', partial['status'] == 'working')
    stop = attach.handle(store, 'stop', dict(pay, stop_hook_active=False, last_assistant_message='Working on CSV.'), 'claude')
    check('Stop asks once to revise the goals', stop and stop.get('decision') == 'block' and '--add' in stop['reason'] and '--keep' in stop['reason'], stop)
    again = attach.handle(store, 'stop', dict(pay, stop_hook_active=False, last_assistant_message='Still on CSV.'), 'claude')
    check('asked once', not (again and 'changed the request' in again.get('reason', '')), again)

    print('④ revising: --add with a new verification command; existing checks never change')
    task = attach.set_done(store, tid, ['CSV export writes one row per item'], add=True, checks=['["python3","-c","print(2)"]'])
    data = task['data']
    check('rev 2: D1 D2 kept, D3 added', data['done_rev'] == 2 and [d['id'] for d in data['done'] if d['id'][0] == 'D'] == ['D1', 'D2', 'D3']
          and data['done_history'][-1]['added'] == ['D3'], data['done_history'][-1])
    check('verification goal added: C1 unchanged, C2 new', data['development']['checks'] == [['python3', 'verify.py'], ['python3', '-c', 'print(2)']]
          and [d['id'] for d in data['done'] if d['id'][0] == 'C'] == ['C1', 'C2'])
    check('pending cleared and recorded as the reason', not data.get('requirements_pending') and data['done_history'][-1]['because'].startswith('Also support CSV'))
    attach.handle(store, 'prompt', dict(pay, prompt='Sort the report by item name'), 'claude')
    task = attach.set_done(store, tid, [], keep=True)
    check('--keep: rev 3, same items, marked kept', task['data']['done_rev'] == 3 and task['data']['done_history'][-1]['kept'] is True
          and len([d for d in task['data']['done'] if d['id'][0] == 'D']) == 3)
    try:
        attach.set_done(store, tid, [], checks=['not json'])
        check('malformed check refused', False)
    except ValueError:
        check('malformed check refused', True)
    print('⑤ the review is bound by the change; a change during the review reopens the work')
    original = providers.Provider
    providers.Provider = FakeReviewer
    try:
        task = store.get(tid)
        FakeReviewer.verdict = all_met(task)
        attach.claim(store, tid, summary='report with CSV, sorted')
        FakeReviewer.during = lambda: attach.record_prompt(store, store.get(tid), 'Add a grand total line at the end', 's1')
        task = attach.run_verification(engine, tid)
        FakeReviewer.during = None
        check('reviewer saw the user change in its binding', 'Also support CSV export' in FakeReviewer.prompts[-1] and '"source": "prompt"' in FakeReviewer.prompts[-1])
        check('prompt during the review was queued, not lost', 'feedback_queued' in kinds(store, tid))
        check('verified verdict with a change in flight → working(requirements_changed), not verified',
              task['status'] == 'working' and task['data']['reason_code'] == 'requirements_changed'
              and task['data']['requirements_pending']['text'].startswith('Add a grand total'), (task['status'], task['data'].get('reason_code')))
        task = attach.set_done(store, tid, ['A grand total line ends the report'], add=True)
        FakeReviewer.verdict = all_met(task)
        attach.claim(store, tid, summary='with grand total')
        task = attach.run_verification(engine, tid)
        check('after revising (rev 4) the next review verifies', task['status'] == 'verified' and task['data']['done_rev'] == 4)
    finally:
        providers.Provider = original
        FakeReviewer.during = None

    print('⑥ user-fixed definitions: the executor extends, never replaces')
    root2 = make_repo(base, 'repo2')
    task2 = attach.create(store, root2, 'Add a --json flag to the report', 'claude', done=['--json prints valid JSON'])
    check('user definitions = rev 1 from creation', task2['data']['done_rev'] == 1 and task2['data']['done_fixed']['origin'] == 'user')
    try:
        attach.set_done(store, task2['id'], ['something else'])
        check('executor replace of user items refused', False)
    except ValueError:
        check('executor replace of user items refused', True)
    task2 = attach.set_done(store, task2['id'], ['--json keeps key order stable'], add=True)
    check('--add extends user items, origins kept', [d['origin'] for d in task2['data']['done'] if d['id'][0] == 'D'] == ['user', 'executor'])

    legacy = attach.create(store, make_repo(base, 'repo-legacy'), 'Legacy task before revisions', 'claude')
    with store.lock('task:' + legacy['id']):
        legacy = store.get(legacy['id'])
        legacy['data']['done'] = legacy['data']['done'] + [{'id': 'D1', 'text': 'old item', 'how': 'inspect', 'origin': 'executor'}]
        legacy['data']['done_fixed'] = {'at': '2026-11-01T00:00:00+00:00', 'origin': 'executor', 'turn': 0}
        store.save(legacy, legacy['status'], 'test_setup', {})
    legacy = attach.set_done(store, legacy['id'], ['new item'], add=True)
    check('definitions from before revisions count as rev 1; the change is rev 2', legacy['data']['done_rev'] == 2
          and legacy['data']['done_history'][0]['because'].startswith('initial'), legacy['data']['done_history'])

    print('⑦ busy task: a prompt is queued and applied at the next hook')
    attach.set_switch(store, 'on', root2)
    pay2 = {'cwd': str(root2), 'session_id': 'u1'}
    with store.lock('task:' + task2['id']):
        attach.handle(store, 'prompt', dict(pay2, prompt='Also add a --pretty option'), 'claude')
    check('queued while locked', len(store.inbox(task2['id'])) == 1 and not store.get(task2['id'])['data'].get('requirements_pending'))
    attach.handle(store, 'stop', dict(pay2, stop_hook_active=True, last_assistant_message='x'), 'claude')
    task2 = store.get(task2['id'])
    check('drained at the next hook → pending change', not store.inbox(task2['id']) and task2['data']['requirements_pending']['text'] == 'Also add a --pretty option')

    print('⑧ unattended: a correction marks the definitions stale; the executor revision is adopted')
    from harness.development import create
    root3 = make_repo(base, 'repo3')
    managed = create(store, root3, 'claude', 'Write a slugify function', [], None, 5)
    managed['data']['memory'] = {'mode': 'off'}
    managed['data']['options'].update(auto_handoff=False)
    store.save(managed, 'received', 'test_setup', {})
    mid = managed['id']
    calls = []

    class FakeExecutor:
        def __init__(self, name, home, model=None, timeout=None):
            self.home = Path(home)

        def call(self, task_id, prompt, schema, session=None, workspace=None, lease_fds=()):
            calls.append(prompt)
            n = len(calls)
            (Path(workspace) / ('w%d.txt' % n)).write_text(str(n))
            log = self.home / 'runs' / task_id / ('e%d.jsonl' % n)
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text('')
            proposals = {1: ['slugify lowercases and joins words with dashes'],
                         2: ['slugify lowercases and joins words with dashes', 'slugify strips accents'],
                         3: ['should be ignored: not stale']}[n] if n <= 3 else []
            if n == 1:
                store.enqueue(task_id, 'Also strip accents (é → e)', None)  # the user corrects while turn 1 runs
            answer = {'summary': 'turn %d' % n, 'finished': False, 'remaining': ['more'], 'question': 'stop for the test' if n == 3 else '',
                      'done_proposed': proposals}
            return answer, {'call_id': 'x%d' % n, 'session': 'ex', 'provider': 'claude', 'requested_model': None, 'reported_models': [],
                            'context': {'tokens': 1000, 'source': 'fake', 'window': None}, 'seconds': 0.1, 'usage': {}, 'log': str(log), 'invocation': ''}

    providers.Provider = FakeExecutor
    try:
        engine.run(mid)
    finally:
        providers.Provider = original
    managed = store.get(mid)
    texts = [d['text'] for d in managed['data']['done'] if d['id'][0] == 'D']
    check('turn 2 prompt told the executor the definitions are stale', '"done_stale": true' in calls[1])
    check('revision adopted: rev 2 covers the correction', managed['data']['done_rev'] == 2 and texts[-1] == 'slugify strips accents', texts)
    check('not stale → a proposal is ignored (control)', 'should be ignored: not stale' not in texts)
    check('history: initial, then the correction as the reason', [h['because'][:12] for h in managed['data']['done_history']] == ['initial', 'Also strip a'],
          [h['because'] for h in managed['data']['done_history']])

    print('⑧-b unattended: finishing without revising stale definitions goes back to the executor (no automatic keep)')
    root4 = make_repo(base, 'repo4')
    stale = create(store, root4, 'claude', 'Write a title-case helper', [], None, 6)
    stale['data']['memory'] = {'mode': 'off'}
    stale['data']['options'].update(auto_handoff=False)
    store.save(stale, 'received', 'test_setup', {})
    sid = stale['id']
    calls2 = []

    class StaleExecutor:
        def __init__(self, name, home, model=None, timeout=None):
            self.home = Path(home)

        def call(self, task_id, prompt, schema, session=None, workspace=None, lease_fds=()):
            calls2.append(prompt)
            n = len(calls2)
            (Path(workspace) / ('s%d.txt' % n)).write_text(str(n))
            log = self.home / 'runs' / task_id / ('s%d.jsonl' % n)
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text('')
            if n == 1:
                store.enqueue(task_id, 'Keep small words like "of" lowercase', None)
                answer = {'summary': 'helper written', 'finished': False, 'remaining': ['tests'], 'question': '',
                          'done_proposed': ['title_case capitalises each word']}
            elif n == 2:
                answer = {'summary': 'all done', 'finished': True, 'remaining': [], 'question': '', 'done_proposed': []}
            else:
                answer = {'summary': 'revised', 'finished': False, 'remaining': ['x'], 'question': 'stop for the test',
                          'done_proposed': ['title_case capitalises each word', 'small words such as "of" stay lowercase']}
            return answer, {'call_id': 's%d' % n, 'session': 'st', 'provider': 'claude', 'requested_model': None, 'reported_models': [],
                            'context': {'tokens': 1000, 'source': 'fake', 'window': None}, 'seconds': 0.1, 'usage': {}, 'log': str(log), 'invocation': ''}

    providers.Provider = StaleExecutor
    try:
        engine.run(sid)
    finally:
        providers.Provider = original
    stale = store.get(sid)
    resumed = [r['because'] for r in stale['data']['resumes']]
    check('finished with stale definitions → resumed(definitions_stale), not reviewed', 'definitions_stale' in resumed
          and not stale['data'].get('verdicts') and 'Return done_proposed' in calls2[2], resumed)
    check('no automatic keep was recorded', not any(h.get('kept') for h in stale['data']['done_history']), stale['data']['done_history'])
    check('the next proposal is adopted as rev 2', stale['data']['done_rev'] == 2
          and [d['text'] for d in stale['data']['done'] if d['id'][0] == 'D'][-1].startswith('small words'))

    print('⑨ projections')
    from harness.observer import snapshot, terminal
    snap = snapshot(store, tid)['tasks'][0]
    check('snapshot: done_rev and history', snap['done_rev'] == 4 and len(snap['done_history']) == 4)
    check('terminal twin prints the revision', 'rev 4' in terminal(snapshot(store, tid), 'en'))
    brief = attach.brief_text(store, store.get(task2['id']))
    check('brief: DONE (rev 2) and the REQUIREMENTS CHANGED line', 'DONE (rev 2)' in brief and 'REQUIREMENTS CHANGED' in brief)
    store.close()
    print('⑩ the CLI accepts the order the brief shows: `done ID --add "…"`')
    store = Store(base / 'home')  # the sections above closed theirs
    root10 = make_repo(base, 'repo-cli')
    attach.set_switch(store, 'on', root10)
    attach.handle(store, 'prompt', {'cwd': str(root10), 'session_id': 's10', 'prompt': 'Build a price list with totals'}, 'claude')
    tid = attach.current_task(store, root10)['id']
    attach.set_done(store, tid, ['Totals are printed'])
    before = store.get(tid)['data']['done_rev']
    cli = [sys.executable, str(ROOT / 'bin' / 'cosmos-orbit'), '--home', str(store.home)]
    ran = subprocess.run(cli + ['done', tid, '--add', 'Totals are rounded to cents'], capture_output=True, text=True)
    task = store.get(tid)
    check('CLI `done ID --add "…"` appends the item', ran.returncode == 0 and task['data']['done_rev'] == before + 1
          and task['data']['done'][-1]['text'].endswith('Totals are rounded to cents'), (ran.stderr or ran.stdout)[-300:])
    ran = subprocess.run(cli + ['done', tid, '--add', '--no-such-option', 'x'], capture_output=True, text=True)
    check('…an unknown option is still refused (control)', ran.returncode == 2 and 'unrecognized arguments' in ran.stderr
          and store.get(tid)['data']['done_rev'] == before + 1, ran.stderr[-200:])

    print('⑪ the list cannot be replaced by accident (2026-11-25: six times an open list of up to 201 items was superseded)')
    note = '<agent-message from="lumi-ledger21">\nledger updated · next W141\n</agent-message>'
    check('a teammate message is not the user changing the request: agent', requirements.classify(note) == 'agent')
    check('…a teammate-message too', requirements.classify('<teammate-message teammate_id="x">done</teammate-message>') == 'agent')
    check('…the user writing about an agent message is still a requirement (control)',
          requirements.classify('agent-message 도 무시하게 바꿔 줘') == 'requirement')
    task = attach.set_done(store, tid, ['Totals have a currency sign', 'Empty reports say so', 'Dates are ISO'], add=True)
    open_before = [d['id'] for d in task['data']['done'] if d['id'][0] == 'D']
    rev_before = task['data']['done_rev']
    try:
        attach.set_done(store, tid, ['The current items still cover the request'], keep=True)
        check('--keep with text is refused', False)
    except ValueError as error:
        check('--keep with text is refused', '--because' in str(error), error)
    task = store.get(tid)
    check('…and the list is untouched', [d['id'] for d in task['data']['done'] if d['id'][0] == 'D'] == open_before
          and task['data']['done_rev'] == rev_before and not requirements.closed_items(task['data'], 'superseded')[-1:] == open_before[-1:])
    try:
        attach.set_done(store, tid, ['one line instead of the list'])
        check('a rewrite superseding more than 3 open items is refused without --rewrite', False)
    except ValueError as error:
        check('a rewrite superseding more than 3 open items is refused without --rewrite', '--rewrite' in str(error), error)
    check('…and the list is untouched', [d['id'] for d in store.get(tid)['data']['done'] if d['id'][0] == 'D'] == open_before)
    ran = subprocess.run(cli + ['done', tid, '--keep', 'why they still cover it'], capture_output=True, text=True)
    task = store.get(tid)
    check('CLI `done ID --keep "why"` fails and changes nothing', ran.returncode != 0 and '--because' in (ran.stderr + ran.stdout)
          and [d['id'] for d in task['data']['done'] if d['id'][0] == 'D'] == open_before, (ran.stderr or ran.stdout)[-300:])
    ran = subprocess.run(cli + ['done', tid, '--keep', '--because', 'they still cover it'], capture_output=True, text=True)
    task = store.get(tid)
    check('CLI `done ID --keep --because "why"` keeps the list (control)', ran.returncode == 0 and task['data']['done_history'][-1]['kept']
          and [d['id'] for d in task['data']['done'] if d['id'][0] == 'D'] == open_before, (ran.stderr or ran.stdout)[-300:])
    ran = subprocess.run(cli + ['done', tid, '--rewrite', 'A short report'], capture_output=True, text=True)
    task = store.get(tid)
    check('CLI `done ID --rewrite "…"` still rewrites on purpose (control)', ran.returncode == 0
          and [d['text'] for d in task['data']['done'] if d['id'][0] == 'D'][-1].endswith('A short report')
          and len([d for d in task['data']['done'] if d['id'][0] == 'D']) == 1, (ran.stderr or ran.stdout)[-300:])
    task = attach.record_prompt(store, store.get(tid), note, 'sess-agent')
    check('a teammate message on a defined task asks for no revision', not task['data'].get('requirements_pending')
          and task['data']['prompts'][-1]['kind'] == 'agent', task['data'].get('requirements_pending'))
    task = attach.record_prompt(store, store.get(tid), 'Also add a CSV export of the totals', 'sess-agent')
    check('…the user stating new work still does (control)', bool(task['data'].get('requirements_pending')))
    root9 = base / 'agent-only'
    root9.mkdir()
    check('a teammate message with no open task opens none', attach.handle(store, 'prompt', {'cwd': str(root9), 'session_id': 'a9',
          'prompt': note + ' Refactor the notifier module into two files'}, 'claude') is None
          and not [t for t in store.list() if t.get('root') == str(root9)])
    hint = (ROOT / 'harness' / 'requirements.py').read_text() + (ROOT / 'harness' / 'attach.py').read_text()
    check('the notices show --keep as a bare flag with --because', "--keep --because" in hint and "or with --keep if" not in hint)

    print('\n' + ('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS') + ' · ' + str(base))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
