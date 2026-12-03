#!/usr/bin/env python3
"""A session is not left at "type /clear to continue" (D17, the user 2026-12-03: "가끔 /clear 하시면 이어서 작업이
됩니다. 이렇게만 하고 멈춰 있는 경우가 있어. 질문을 기다리는 형태가 아니면 멈춰 있지 않도록 해.").

Measured in the ledger 2026-12-03: 12-01 17:10 KST a session stopped at its handoff with an answer about the handoff
only; Orbit waited 54 minutes for a decision asked two answers earlier (manager: waiting_for_user) and the screen showed
no question. The hooks.log pairs "did not take the task over within 25s" then "expired_busy" (11-26..11-30) were
not stalls: the fresh session took the task over a second later and was already working when the carry line came.
① auto is the handoff mode when nothing is set; tell only when set (control)
② the handoff notice names the question the work waits on when the answer did not ask it; control: a task at work
   names none
③ the checkpoint request tells the session not to ask the user to type /clear
"""
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'

from harness import attach, continuity  # noqa: E402
from harness.store import Store  # noqa: E402

FAILED = []


def check(label, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + label + ('' if ok else '  ' + str(detail)[:300]))
    if not ok:
        FAILED.append(label)


store = Store(Path(tempfile.mkdtemp(prefix='orbit-no-stall-')))
check('① nothing set: auto', continuity.handoff_mode(store) == 'auto')
continuity.set_handoff_mode(store, 'tell')
check('① control: tell when set', continuity.handoff_mode(store) == 'tell')
continuity.set_handoff_mode(store, 'auto')

waiting = {'id': 'x', 'status': 'needs_input', 'workspace': '/tmp', 'prompt': 'p',
           'data': {'reason': 'D32 표를 DROP 할까요?', 'done': []}}
working = {'id': 'y', 'status': 'working', 'workspace': '/tmp', 'prompt': 'p', 'data': {'done': []}}
check('② the question the work waits on is named', attach.open_question(waiting) == 'D32 표를 DROP 할까요?',
      attach.open_question(waiting))
check('② control: a task at work waits on no question', attach.open_question(working) == '')
source = (ROOT / 'harness' / 'attach.py').read_text()
check('② the told notice says what it waits for', "'Orbit waits for your answer to: %s" in source)
check('③ the checkpoint request: no asking the user for /clear',
      'Do not "\n            "ask the user to type /clear or /new' in source)
store.close()
print('\n%d failed' % len(FAILED) if FAILED else '\nall passed')
sys.exit(1 if FAILED else 0)
