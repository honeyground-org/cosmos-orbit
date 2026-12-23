"""Attach Orbit to the user's own Claude Code or Codex session.

One task record ("ledger") per project at a time. Host hooks (SessionStart · UserPromptSubmit · Stop · PreCompact) read the
current task and return a short brief; the executor is the user's own session, so Orbit never calls a model here
except for the one independent review after a completion claim. Nothing in this module changes task files.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

from .store import now

DEFAULT_KEY = 'auto'            # preference: 'on' | 'off'  (global default)
PROJECT_PREFIX = 'project:'     # preference per project root: 'on' | 'off'
HOOK_MARK = 'cosmos-orbit hook'  # identifies Orbit entries inside host hook files
HOOK_EVENTS = (('SessionStart', 'session-start', 20), ('UserPromptSubmit', 'prompt', 20), ('Stop', 'stop', 600),
               ('PreCompact', 'pre-compact', 30))
# StopFailure: a turn ended on an API error (a usage limit among them); Codex has no such event, its limit is read
# from its transcript at the next prompt. PreToolUse (shell calls only, offload.py): both hosts have it, with the same
# output contract (Claude Code 2.1.327 hook docs; codex-cli 0.167.1's embedded pre-tool-use schema, matcher alias Bash).
PRE_TOOL = ('PreToolUse', 'pre-tool', 5)
# PostToolUse (lean.py): a large output from an outside source is kept whole in Orbit's index and the session gets its
# shape and the parts that match. Claude Code replaces any tool's output (updatedToolOutput, in the tool's own shape);
# Codex 0.177 replaces MCP output only (updatedMCPToolOutput), so its matcher takes MCP calls only.
POST_TOOL = ('PostToolUse', 'post-tool', 10)
HOST_EVENTS = {'claude': HOOK_EVENTS + (('SessionEnd', 'session-end', 10), ('StopFailure', 'stop-failure', 10), PRE_TOOL,
                                        POST_TOOL),
               'codex': HOOK_EVENTS + (PRE_TOOL, POST_TOOL)}
HOOK_MATCHERS = {'PreToolUse': 'Bash', 'PostToolUse': 'mcp__.*'}  # every other event takes every occurrence
# Claude Code's PreToolUse also takes the Agent call (Task: its earlier name): subagents.py counts a session's subagents
# there and refuses the one past the limit. Codex has no such call; its matcher stays the shell's.
HOST_MATCHERS = {'claude': {'PreToolUse': 'Bash|Agent|Task', 'PostToolUse': 'mcp__.*|WebFetch|Bash'}}
QUIET_EVENTS = ('PreToolUse', 'PostToolUse')   # run on every matched call: no status line
CLOSED = ('verified', 'stalled', 'interrupted', 'closed')  # closed: untouched for 12 h, or continued elsewhere (lifecycle)
CLAIM_WORDS = re.compile(r'(완료|끝났|마쳤|구현했|수정했|반영했|\bdone\b|completed|finished|implemented|all set|\bfixed\b|verified)', re.I)
# The claim words, negated in the same clause: '완료로 주장하지 않습니다', '완료로 기록한 건 없어요', 'not done yet'.
NEGATED_CLAIM = re.compile(r"(완료|끝났|마쳤|구현했|수정했|반영했)[^\n.,!?고며]{0,10}?(않|아니|없|못)"
                           r"|(아직|안|못)\s?(완료|끝났|마쳤|구현|수정|반영)"
                           r"|\b(not|never|isn't|wasn't|aren't|hasn't|haven't)\b[^\n.,;!?]{0,20}?"
                           r"\b(done|completed|finished|implemented|fixed|verified)\b", re.I)
ASKS_USER = re.compile(r"(\?|할까요|될까요|괜찮을까요|좋을까요|드릴까요|하시겠어요|해\s?주세요)[\s*_`)]*$")


def claims_completion(message):
    """True when a reply's last part says the task is done. Not a claim (both misfires seen 2026-11-05): a reply that
    ends by asking the user, claim words only in a table or status row ('| D1 | ✅ 완료 |'), or only negated
    ('완료로 주장하지 않습니다'). The stop guard blocked an answer to the user's own question for each of these."""
    lines = [line.strip() for line in str(message or '')[-1500:].splitlines() if line.strip()]
    prose = [line for line in lines if not line.startswith('|')]
    if prose and ASKS_USER.search(prose[-1]):
        return False
    return any(CLAIM_WORDS.search(NEGATED_CLAIM.sub(' ', line)) for line in prose)


# The end of a reply that hands the user a question or a choice: ASKS_USER, also before a closing period or bracket
# ('확인해 주세요.'), plus request and proposal endings ('알려 주세요', '하실래요', 'let me know …') that wait for the
# user's word.
ASKS_OR_OFFERS = re.compile(r"(\?|？|할까요|될까요|괜찮을까요|좋을까요|드릴까요|하시겠어요|하실래요|어떨까요|어떠세요|"
                            r"주세요|주시겠어요|주실래요|주시면\s?됩니다|\blet me know\b[^\n]*)[\s*_`).!。]*$", re.I)
# An offer made on the user's word, anywhere in the last line: '원하시면 PR 까지 올리겠습니다.', 'If you'd like, I can …'.
OFFERS_IF = re.compile(r"(원하시면|원하신다면|원하실\s?경우|필요하시면|필요하다면|괜찮으시면|괜찮다면|말씀해\s?주시면|"
                       r"말씀하시면|알려\s?주시면|\bif you(?:'d| would)? (?:like|want|prefer)\b|\bshould you (?:want|wish)\b)", re.I)


def asks_user(message):
    """True when a reply ends by asking the user something or handing them a choice: its last prose line (table rows
    and code fences aside) ends with a question or a request for their word. Such a stop is the user's to answer, even
    when the executor recorded no question (claim --question): measured 2026-11-24 15:51:23 KST (task 28d857f94be3), an
    answer that ended "… 진행할까요?" (shall I go ahead?) was cleared by the supervisor's automatic handoff
    1.2 s later, before the user could read it."""
    lines = [line.strip() for line in str(message or '')[-1500:].splitlines() if line.strip()]
    prose = [line for line in lines if not line.startswith('|') and not line.startswith('```')]
    return bool(prose) and bool(ASKS_OR_OFFERS.search(prose[-1]) or OFFERS_IF.search(prose[-1]))


# ---------------------------------------------------------------- questions that hold only what they are about

def open_items(data):
    """The D items still to prove: no evidence recorded yet."""
    evidence = data.get('done_evidence') or {}
    return [d['id'] for d in data.get('done') or [] if d['id'].startswith('D') and not evidence.get(d['id'])]


def open_asks(data):
    """The questions the user has not answered yet (claim --question), oldest first."""
    return [a for a in data.get('asks') or [] if not a.get('answered_at')]


def held_items(data):
    """The D items an unanswered question holds: nothing else waits for the user."""
    held = set()
    for ask in open_asks(data):
        held.update(ask.get('blocks') or [])
    return held


def follow_ledger(store, task_id, environ=None):
    """The session that writes this task's ledger (done, evidence, claim) works on it: bind it here when its binding names
    another task. Measured 2026-12-07 11:37 KST: this repository's own session attached a new request in another
    checkout and worked on it (D1, D6 proven), but stayed bound to the voice task, which waited for the user; at its
    stop the guard read that waiting task and let it stop with D2-D5 open, and the new task had no session for the
    guard or the patrol to send back. Returns the task it was bound to before, or None when nothing moved."""
    env = os.environ if environ is None else environ
    if env.get('CLAUDE_CODE_SESSION_ID') and env.get('CLAUDE_CODE_ENTRYPOINT') != 'sdk-cli':
        session = env['CLAUDE_CODE_SESSION_ID']
    elif env.get('CODEX_THREAD_ID') and not env.get('CLAUDE_CODE_SESSION_ID'):
        session = env['CODEX_THREAD_ID']
    else:
        return None                                      # no session, or a helper run another session started
    binding = store.session_task(session)
    if binding and (binding['ended'] or binding['task_id'] == task_id):
        return None                                      # already here, or an ended session is not revived
    task = store.get(task_id)
    if task['status'] in CLOSED or task['data'].get('mode') != 'attached':
        return None
    previous = binding['task_id'] if binding else None
    store.bind_session(session, task_id, task['workspace'])
    if previous and previous != NO_TASK:
        _withdraw_moved(store, previous, session)
    with store.db:
        store._event(task_id, 'session_followed', {'session': session, 'from': previous, 'layer': 'control'})
    if previous and previous != NO_TASK:
        try:
            with store.db:
                store._event(previous, 'session_left', {'session': session, 'to': task_id, 'layer': 'control'})
        except Exception:  # noqa: BLE001 - the old task's record is a note only
            pass
    return previous


def asks_list(store):
    """Every question the user has not answered yet, across open attached tasks, oldest first: where it was asked,
    what it holds, and whether the rest of that task goes on meanwhile."""
    from .attention import question
    rows = []
    for (tid,) in store.db.execute("SELECT id FROM tasks WHERE status IN ('working','needs_input','checking','verifying')").fetchall():
        task = store.get(tid)
        if task['data'].get('mode') != 'attached':
            continue
        items = list(open_asks(task['data']))
        if not items and task['status'] == 'needs_input':
            items = [{'at': task['updated'], 'text': question(task), 'blocks': ['all']}]
        for ask in items:
            rows.append({'task': tid, 'where': Path(task['workspace']).name, 'at': ask['at'], 'question': ask['text'][:300],
                         'session': ask.get('session') or (task['data'].get('context_live') or {}).get('session'),
                         'holds': ask.get('blocks') or ['all'], 'repeats': ask.get('repeats', 0),
                         'goes_on': task['status'] == 'working'})
    return sorted(rows, key=lambda r: r['at'])


def same_question(a, b):
    """Two questions that ask the same thing: equal once spaces and punctuation go, one inside the other, or sharing
    most of their words (2026-11-30: one Codex task asked about the same live-device setup 7 times, worded anew)."""
    from .requirements import _compact
    x, y = _compact(a or ''), _compact(b or '')
    if not x or not y:
        return False
    if x == y or (min(len(x), len(y)) >= 12 and (x in y or y in x)):
        return True
    wx, wy = set(re.findall(r'\w{2,}', (a or '').lower())), set(re.findall(r'\w{2,}', (b or '').lower()))
    return len(wx) >= 3 and len(wy) >= 3 and len(wx & wy) / len(wx | wy) >= 0.6


def _withdraw_moved(store, task_id, session):
    """The session left this task: the change it typed here and nobody folded into the items yet was the new task's
    request, not a change of this one (12-07 11:19: a new request typed into the session of a task waiting for the user was
    recorded as that task's changed request). The pending change goes, and a question the task waited on waits again."""
    from .simple_loop import stop_for_input
    try:
        with store.lock('task:' + task_id):
            old = store.get(task_id)
            data = old['data']
            pending = data.get('requirements_pending') or {}
            said = ' '.join(str(pending.get('text') or '').split())[:200]
            mine = any(p.get('session') == session and ' '.join(str(p.get('text') or '').split())[:200] == said
                       for p in data.get('prompts') or [])
            if not pending or not mine or old['status'] in CLOSED:
                return False
            data.pop('requirements_pending', None)
            for ask in data.get('asks') or []:          # the new request answered none of them
                if ask.get('answered_at') and ' '.join(str(ask.get('answer') or '').split())[:200] == said:
                    ask.pop('answered_at', None)
                    ask.pop('answer', None)
            store.save(old, old['status'], 'requirement_moved', {'session': session, 'text': (pending.get('text') or '')[:200],
                                                                 'layer': 'control'})
            asked = (data.get('executor_result') or {}).get('question') or ''
            proven = [e.get('at') or '' for entries in (data.get('done_evidence') or {}).values() for e in entries]
            if asked and old['status'] == 'working' and (data.get('claimed_at') or '') >= max(proven or ['']):
                stop_for_input(store, old, asked)
            return True
    except (RuntimeError, ValueError):
        return False


def _blocks(data, blocks):
    """--blocks as given: 'all' or D IDs (comma or space separated), checked against the list."""
    words = [w for w in re.split(r'[\s,]+', ' '.join(blocks) if isinstance(blocks, (list, tuple)) else str(blocks)) if w]
    if any(w.lower() == 'all' for w in words):
        return list(open_items(data)) or ['all']
    known = {d['id'] for d in data.get('done') or [] if d['id'].startswith('D')}
    wrong = [w for w in words if w.upper() not in known]
    if wrong or not words:
        raise ValueError('--blocks takes D items of this task (%s) or all; not: %s'
                         % (' '.join(sorted(known, key=lambda i: int(i[1:]) if i[1:].isdigit() else 0)), ' '.join(wrong) or '(nothing)'))
    return sorted({w.upper() for w in words}, key=lambda i: int(i[1:]) if i[1:].isdigit() else 0)


BRIEF_LIMIT = 2400
MIN_TASK_PROMPT = 20


# ---------------------------------------------------------------- settings

def project_root(path=None):
    """Git top level when inside a repository, otherwise the directory itself."""
    path = Path(path or os.getcwd()).expanduser().resolve()
    try:
        result = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'],
                                capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and result.stdout.strip():
            return Path(result.stdout.strip()).resolve(), True
    except (OSError, subprocess.TimeoutExpired):
        pass
    return path, False


def normalise(value):
    value = str(value or '').strip().lower()
    if value in ('on', '1', 'true', 'yes'):
        return 'on'
    if value in ('off', '0', 'false', 'no'):
        return 'off'
    return None


def resolve(store, root):
    """Winner first: ORBIT environment → project setting → enclosing folder → global default → off.

    A switch stored on a folder that is not itself a repository (`cosmos-orbit on ~/work`) covers every
    repository beneath it, so a workspace holding many repositories is one command, and a repository
    cloned there later is covered too. The nearest stored switch wins, so `off` in one repository still
    silences it."""
    root = Path(root).resolve()
    env = normalise(os.environ.get('ORBIT') or os.environ.get('COSMOS_ORBIT'))
    if env:
        return env, 'environment'
    value = normalise(store.preference(PROJECT_PREFIX + str(root)))
    if value:
        return value, 'project'
    for parent in root.parents:
        value = normalise(store.preference(PROJECT_PREFIX + str(parent)))
        if value:
            return value, 'folder:' + str(parent)
    value = normalise(store.preference(DEFAULT_KEY))
    if value:
        return value, 'default'
    return 'off', 'unset'


def set_switch(store, value, path=None, global_default=False):
    value = normalise(value)
    if value is None:
        raise ValueError('Use on or off')
    if global_default:
        store.preference(DEFAULT_KEY, value)
        return {'scope': 'default', 'value': value}
    root, _ = project_root(path)
    store.preference(PROJECT_PREFIX + str(root), value)
    return {'scope': 'project', 'root': str(root), 'value': value}


def settings_view(store, path=None):
    root, is_git = project_root(path)
    value, source = resolve(store, root)
    projects = {}
    for row in store.db.execute("SELECT key, value FROM preferences WHERE key LIKE ?", (PROJECT_PREFIX + '%',)):
        projects[row[0][len(PROJECT_PREFIX):]] = row[1]
    current = store.attached(str(root))
    return {'home': str(store.home), 'hooks': {host: hook_status(host) for host in ('claude', 'codex')},
            'default': normalise(store.preference(DEFAULT_KEY)) or 'off', 'projects': projects,
            'here': {'root': str(root), 'git': is_git, 'orbit': value, 'source': source,
                     'task': current, 'effective': value == 'on' and is_git},
            'environment': os.environ.get('ORBIT') or os.environ.get('COSMOS_ORBIT'),
            'supervision': __import__('harness.supervision', fromlist=['configure']).configure(store),
            'handoff': __import__('harness.continuity', fromlist=['threshold_view']).threshold_view(store, root),
            'offload': _offload_here(store)}


def _offload_here(store):
    from . import offload
    session, host, how = offload.here_session(store)
    return dict(offload.effective(store, session, host), session=session, session_from=how,
                details='cosmos-orbit offload')


# ---------------------------------------------------------------- host hooks

def host_hook_file(host):
    if host == 'claude':
        return Path(os.environ.get('CLAUDE_CONFIG_DIR', '~/.claude')).expanduser() / 'settings.json'
    if host == 'codex':
        return Path(os.environ.get('CODEX_HOME', '~/.codex')).expanduser() / 'hooks.json'
    raise ValueError('Host must be claude or codex')


def _same_code(found):
    """True when an installed console script imports exactly this package: the same modules, each the same content.
    Only attach.py was compared until 2026-11-18, when a checkout that changed routes.py alone had its hooks installed
    as the older installed Orbit, whose routes did not have the change."""
    try:
        target = Path(found).resolve()
        here = Path(__file__).resolve().parent
        mine = sorted(path.name for path in here.glob('*.py'))
        for candidate in target.parent.parent.glob('lib/python*/site-packages/harness'):
            if candidate.resolve() == here:
                return True
            if sorted(path.name for path in candidate.glob('*.py')) == mine and all(
                    (candidate / name).read_bytes() == (here / name).read_bytes() for name in mine):
                return True
    except OSError:
        pass
    return False


def launcher():
    """The shortest command that runs this exact code: `cosmos-orbit` on PATH when it is current, else the checkout.

    An installed launcher may carry older code than the checkout the hooks run from (seen 2026-11-03: the
    executor was told to call `cosmos-orbit done`, the installed copy did not know the command)."""
    found = shutil.which('cosmos-orbit')
    if found and _same_code(found):
        return ['cosmos-orbit']
    checkout = Path(__file__).resolve().parents[1] / 'bin' / 'cosmos-orbit'
    if checkout.is_file():
        return [sys.executable, str(checkout)]
    if found:
        return [found]
    return [sys.executable, '-m', 'harness.cli']


def orbit_command(store=None):
    """How the executor should call Orbit from its shell: --home whenever the store is not the default.

    Always spelled out, never left to HARNESS_HOME: a sandboxed executor shell (Codex) does not inherit the
    environment the hooks ran with (seen 2026-11-03)."""
    parts = [shlex.quote(p) for p in launcher()]
    if store is not None:
        default = Path('~/.local/share/local-harness').expanduser().resolve()
        if store.home != default:
            parts += ['--home', shlex.quote(str(store.home))]
    return ' '.join(parts)


def hook_launcher():
    """Hooks need an absolute command: the installed script when it carries this code, else this checkout."""
    found = shutil.which('cosmos-orbit')
    if found and _same_code(found):
        return [found]
    checkout = Path(__file__).resolve().parents[1] / 'bin' / 'cosmos-orbit'
    return [sys.executable, str(checkout)] if checkout.is_file() else [sys.executable, '-m', 'harness.cli']


def hook_entries(host, home=None):
    base = ' '.join(shlex.quote(p) for p in hook_launcher())
    if home:
        base += ' --home ' + shlex.quote(str(home))
    entries = {}
    for event, name, timeout in HOST_EVENTS.get(host, HOOK_EVENTS):
        hook = {'type': 'command', 'timeout': timeout, 'statusMessage': 'Orbit',
                'command': base + ' hook ' + name + ' --host ' + host}
        if event in QUIET_EVENTS:
            hook.pop('statusMessage')
        entries[event] = {'matcher': HOST_MATCHERS.get(host, HOOK_MATCHERS).get(event, ''), 'hooks': [hook]}
    return entries


# `hooks install --home H` writes `cosmos-orbit --home H hook …`, which HOOK_MARK alone does not find: such hooks were
# installed again beside themselves, never uninstalled, and reported missing (found 2026-11-18 driving the CLI).
HOOK_COMMAND = re.compile(r'cosmos-orbit\b.*\shook\s+(?:session-start|prompt|stop|pre-compact|session-end|stop-failure'
                          r'|pre-tool|post-tool)\b')


def _is_ours(entry):
    return any(HOOK_MARK in command or HOOK_COMMAND.search(command)
               for command in (str(hook.get('command', '')) for hook in (entry.get('hooks') or []) if isinstance(hook, dict)))


def _read(path):
    if not path.is_file():
        return {}
    with path.open(encoding='utf-8') as handle:
        raw = handle.read(2000001)
    if len(raw) > 2000000:
        raise ValueError('Host hook file is too large to edit safely: ' + str(path))
    data = json.loads(raw) if raw.strip() else {}
    if not isinstance(data, dict):
        raise ValueError('Host hook file must contain a JSON object: ' + str(path))
    return data


def _write(path, data, backup=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.is_file():
        shutil.copy2(path, path.with_name(path.name + '.bak-orbit-' + time.strftime('%Y%m%d-%H%M%S')))
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('w', encoding='utf-8') as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    os.replace(temporary, path)


def install_hooks(host, home=None):
    path = host_hook_file(host)
    data = _read(path)
    hooks = data.setdefault('hooks', {})
    if not isinstance(hooks, dict):
        raise ValueError('hooks must be an object in ' + str(path))
    wanted = hook_entries(host, home)
    for event, entry in wanted.items():
        current = [e for e in (hooks.get(event) or []) if isinstance(e, dict) and not _is_ours(e)]
        current.append(entry)
        hooks[event] = current
    _write(path, data)
    return {'host': host, 'file': str(path), 'installed': True, 'events': list(wanted)}


def uninstall_hooks(host):
    path = host_hook_file(host)
    data = _read(path)
    hooks = data.get('hooks') or {}
    removed = 0
    for event in list(hooks):
        kept = [e for e in hooks[event] if not (isinstance(e, dict) and _is_ours(e))]
        removed += len(hooks[event]) - len(kept)
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event)
    if removed:
        _write(path, data)
    return {'host': host, 'file': str(path), 'removed': removed}


def hook_status(host):
    path = host_hook_file(host)
    try:
        hooks = _read(path).get('hooks') or {}
    except ValueError as error:
        return {'file': str(path), 'installed': False, 'error': str(error)}
    wanted = HOST_EVENTS.get(host, HOOK_EVENTS)
    present = [event for event, _, _ in wanted if any(isinstance(e, dict) and _is_ours(e) for e in hooks.get(event) or [])]
    matchers = HOST_MATCHERS.get(host, HOOK_MATCHERS)
    # An entry from before its matcher grew (PreToolUse took only Bash before the Agent call, 2026-11-24): present but
    # deaf to part of what it should hear, so not installed until `hooks install` writes it again.
    outdated = [event for event in present if event in matchers and not any(
        isinstance(e, dict) and _is_ours(e) and e.get('matcher', '') == matchers[event] for e in hooks.get(event) or [])]
    status = {'file': str(path), 'installed': len(present) == len(wanted) and not outdated, 'events': present,
              'cli': bool(shutil.which(host))}
    if outdated:
        status['outdated'] = outdated
        status['fix'] = 'cosmos-orbit hooks install'
    if present and len(present) < len(wanted):
        # An installation from before a hook was added: true, and one command away (seen with PreToolUse, 2026-11-18).
        status['missing'] = [event for event, _, _ in wanted if event not in present]
        status['fix'] = 'cosmos-orbit hooks install'
    return status


# ---------------------------------------------------------------- task record

def current_task(store, root):
    root = Path(root).resolve()
    task_id = store.attached(str(root))
    if not task_id:
        return None
    try:
        task = store.get(task_id)
    except ValueError:
        store.detach(str(root))
        return None
    if task['data'].get('mode') != 'attached':
        return None
    return task


LEARNED_KEY = 'learned_prompt_endings'


def learned(store):
    """How the executor decided 'unsure' messages on this installation (stays in the local store)."""
    try:
        return json.loads(store.preference(LEARNED_KEY) or '{}')
    except ValueError:
        return {}


def remember_label(store, task_id, text, label, by):
    from .requirements import learn, ending_key
    table = learn(learned(store), text, label)
    store.preference(LEARNED_KEY, json.dumps(table, ensure_ascii=False))
    with store.db:
        store._event(task_id, 'prompt_labeled', {'ending': ending_key(text), 'label': label, 'by': by})


def workspace_marks(root):
    """A cheap fingerprint of what changed in the working tree: status lines, their sizes and times, and HEAD."""
    try:
        out = subprocess.run(['git', '-C', str(root), 'status', '--porcelain=v1', '-z'], capture_output=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    digest = hashlib.sha256(out + (_head(root) or '').encode())
    for entry in out.split(b'\0'):
        if len(entry) > 3:
            try:
                info = (Path(root) / os.fsdecode(entry[3:])).stat()
                digest.update(('%d:%d' % (info.st_mtime_ns, info.st_size)).encode())
            except OSError:
                digest.update(b'gone')
    return digest.hexdigest()


def recent_prompts(path, current, limit=3):
    """The user's last few prompts before this one, from the host's own transcript (Claude Code or Codex)."""
    from .requirements import classify
    from .continuity import tail_lines
    if not path:
        return []
    try:
        lines = tail_lines(path, 1_000_000)
    except OSError:
        return []
    found = []
    for line in lines:
        if '"user' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        text = None
        if event.get('type') == 'user' and not event.get('isMeta') and not event.get('isSidechain'):
            content = (event.get('message') or {}).get('content')
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                parts = [c.get('text', '') for c in content if isinstance(c, dict) and c.get('type') == 'text']
                text = '\n'.join(parts) if parts and len(parts) == len(content) else None
        elif event.get('type') == 'event_msg' and (event.get('payload') or {}).get('type') == 'user_message':
            text = event['payload'].get('message')
        if text and text.strip() and classify(text) not in ('system', 'trivial'):
            found.append(text.strip())
    if found and found[-1] == (current or '').strip():
        found.pop()
    return found[-limit:]


NO_TASK = ''  # a session row with no task: the session was seen without one, so it never inherits another's later
SESSION_LOCK_WAIT = 2.0  # seconds; the sessions lock is held only for one check and one write


def _pane():
    from .typist import detect
    return detect()


def _owner_pane(store, session):
    """(pane, holds) for the session that wrote a handoff: the pane it last ran in (None when unknown) and whether
    it still holds it (no newer session seen there since). Hooks record every session's pane (wake.note)."""
    if not session:
        return None, False
    row = store.db.execute('SELECT target, at FROM terminals WHERE session=? AND kind IS NOT NULL', (session,)).fetchone()
    if not row or not row['target']:
        return None, False
    newer = store.db.execute('SELECT 1 FROM terminals WHERE target=? AND at>? AND session!=?',
                             (row['target'], row['at'], session)).fetchone()
    return row['target'], newer is None


CLOSED_TASK_TTL = 12 * 3600  # as long as an open handoff invitation lasts (continuity.INVITE_TTL_SECONDS)


def _closed_long_ago(store, task):
    """When every session of this open task was closed (SessionEnd) more than CLOSED_TASK_TTL ago, the time the
    last one closed; otherwise None. A new terminal then starts its own task instead of continuing this one.

    Observed 2026-11-05 (replayed on 1bc4852): the session was closed; 20 hours later a new terminal in the folder
    took its task, and its unrelated request was recorded as a correction of it. A terminal opened minutes after
    the close still continues (a host restart), and the closed session itself resumed keeps its task."""
    if task['status'] in CLOSED:
        return None
    rows = store.task_sessions(task['id'])
    if not rows or any(not r['ended'] for r in rows):
        return None
    from datetime import datetime, timezone
    last = max(r['ended'] for r in rows)
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds()
    except ValueError:
        return None
    return last if age > CLOSED_TASK_TTL else None


def _live_owners(store, task_id, session, *also_ignore):
    return [r for r in store.task_sessions(task_id) if not r['ended'] and r['session'] != session and r['session'] not in also_ignore]


def _transcript_facts(path, limit=2_000_000):
    """(replied, lineage) from the head of a Claude Code transcript or a Codex rollout file: whether the
    conversation already has an assistant reply (None when unknown), and the session ids its entries carry
    (a conversation resumed under a new id keeps its earlier entries)."""
    lineage = set()
    if not path:
        return None, lineage
    try:
        with open(path, 'rb') as stream:
            data = stream.read(limit)
    except OSError:
        return None, lineage
    replied = False
    for line in data.decode('utf-8', 'replace').splitlines():
        if '"assistant"' not in line and '"sessionId"' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue                                     # the last line of the read may be cut
        if not isinstance(event, dict):
            continue
        if event.get('sessionId'):
            lineage.add(event['sessionId'])
        payload = event.get('payload') if isinstance(event.get('payload'), dict) else {}
        if (event.get('type') == 'assistant' and not event.get('isSidechain')) or (
                event.get('type') == 'response_item' and payload.get('type') == 'message' and payload.get('role') == 'assistant'):
            replied = True
    return replied, lineage


def resolve_task(store, root, session, source=None, transcript=None):
    """The task this session works on. Several sessions can be open in one project at once, and a new session
    (a new terminal, or /clear) does not say which session it follows. So only a session Orbit sees for the
    first time, at the start of its conversation, may inherit a task, and only when that is unambiguous: a
    handoff checkpoint invited the next session (one taker), or nobody else is working on the project's latest
    task (its sessions ended — Claude Code reports SessionEnd). A session seen before without a task, or one
    already in conversation when Orbit first sees it (the switch was turned on mid-session), starts its own."""
    from .continuity import invitation_open
    root = Path(root).resolve()
    if not session:
        return current_task(store, root)
    row = store.session_task(session)
    if row and row['task_id']:
        try:
            task = store.get(row['task_id'])
            here = Path(task['workspace']).resolve() == root
            # A session keeps its open task wherever its shell moves: the agent's `cd` changes the hook's cwd.
            if task['data'].get('mode') == 'attached' and (here or task['status'] not in CLOSED):
                if row.get('ended'):
                    store.bind_session(session, task['id'], task['workspace'])  # it came back (resume): live again
                return task
        except ValueError:
            pass
    for item in store.list():
        # Tasks from before session binding list their sessions in the ledger: a member finds its own task.
        if Path(item['workspace']).resolve() != root or item['status'] in CLOSED:
            continue
        task = store.get(item['id'])
        if task['data'].get('mode') == 'attached' and session in (task['data'].get('session_ids') or []) \
                and not store.task_sessions(task['id']):
            store.bind_session(session, task['id'], root)
            return task
    if row:
        return None                                      # seen before without a task: it never inherits one later
    replied, lineage = _transcript_facts(transcript)
    for earlier in sorted(lineage - {session}):
        # The same conversation resumed under a new id: its own task, not another session's.
        bound = store.session_task(earlier)
        if not bound or not bound['task_id']:
            continue
        try:
            task = store.get(bound['task_id'])
        except ValueError:
            continue
        if task['data'].get('mode') == 'attached' and Path(task['workspace']).resolve() == root and task['status'] not in CLOSED:
            store.bind_session(session, task['id'], root)
            return task
    # The host says when a conversation is new (startup, /clear); without SessionStart (switch turned on
    # mid-session, a Codex /new) the transcript tells: no assistant reply yet. A resume or a compaction is not new.
    fresh = source in ('startup', 'clear') or (source is None and not replied)
    if not fresh:
        store.bind_session(session, NO_TASK, root)       # already in conversation when first seen: never inherits
        return None
    # Which open handoff is this session's? Several can be open in one project at once (one pane told, another
    # where Orbit typed /clear). Observed 2026-11-04: a fresh session in the pane where Orbit had just typed /clear
    # took the newer handoff of a session that was still working in another pane; its own request was held and
    # never delivered, and the two sessions then took turns on the other task. So the pane decides, time only orders.
    here = (_pane() or {}).get('target')
    invited, busy = [], False
    for item in store.list():
        if item['status'] in CLOSED:
            continue
        same_folder = Path(item['workspace']).resolve() == root
        if not same_folder and not (here and source == 'clear'):
            continue                                     # another folder's handoff: only a /clear in its own pane takes it
        task = store.get(item['id'])
        state = task['data'].get('handoff_state') or {}
        if task['data'].get('mode') == 'attached' and invitation_open(state):
            if state.get('state') == 'auto' and state.get('panel'):
                if here != state['panel']:
                    continue                             # Orbit typed /clear in another pane: that session takes it
                mine = True                              # Orbit typed /clear here, for this task
            else:
                pane, holds = _owner_pane(store, state.get('session'))
                if pane and pane != here and holds:
                    continue                             # its session still holds another pane: /clear there takes it
                # The session's own record is gone once it ended (a /clear ends it before the fresh one starts), so
                # the pane it was told in, kept in the handoff, still says where its /clear comes from.
                # After a failed auto handoff the user is told to /clear in the pane Orbit typed into (`panel`).
                mine = bool(here) and here in (pane, state.get('pane'), state.get('panel'))
            # The task's folder is where the shell was when it began: an agent that cd'd into a worktree leaves it
            # there, while the fresh session after /clear starts where the host was launched. Observed 2026-11-04
            # 17:40: Orbit typed /clear in the pane, the fresh session started one folder up, skipped its own
            # handoff for the folder, and the user's carried request ("merge and install") was never run.
            if not same_folder and not mine:
                continue
            invited.append((mine, state.get('at') or task['updated'], task))
    invited.sort(key=lambda row: row[1], reverse=True)   # newest first …
    invited.sort(key=lambda row: not row[0])             # … after this pane's own (a stable sort keeps that order)
    for _, _, candidate in invited:
        try:
            with store.lock('task:' + candidate['id']), store.lock('sessions:' + candidate['id'], timeout=SESSION_LOCK_WAIT):
                task = store.get(candidate['id'])
                state = task['data'].get('handoff_state') or {}
                if not invitation_open(state):
                    continue                             # taken by another new session, compacted or expired
                if _live_owners(store, task['id'], session, state.get('session')):
                    continue                             # a new session already took the task after its owner ended
                state.update(state='adopted', adopted_by=session, adopted_from=state.get('state'))
                store.save(task, task['status'], 'handoff_adopted', {'session': session, 'layer': 'context',
                                                                     'from': state['adopted_from']})
                store.bind_session(session, task['id'], root)
                if state.get('session') and state['session'] != session:
                    store.end_session(state['session'])  # handed off; Codex reports no SessionEnd, so say it here
                return store.get(task['id'])
        except (RuntimeError, ValueError):
            busy = True                                  # never adopt without the lock; try again on its next event
    row = store.session_task(session)
    if row and row['task_id']:
        try:
            return store.get(row['task_id'])             # the typist handed this pane's task over meanwhile: keep it
        except ValueError:
            pass
    latest = current_task(store, root)
    if latest is not None:
        try:
            # Check and bind as one step: several new sessions can start at once (a multiplexer restoring panes).
            # A short lock of its own, not the task lock, which a running review holds for minutes.
            with store.lock('sessions:' + latest['id'], timeout=SESSION_LOCK_WAIT):
                if not store.task_sessions(latest['id']):
                    prompts = latest['data'].get('prompts') or []
                    creator = next((p.get('session') for p in prompts if p.get('session')), None)
                    if creator and creator != session:
                        store.bind_session(creator, latest['id'], root)  # tasks from before session binding: the creator owns it
                if not _live_owners(store, latest['id'], session):
                    closed = _closed_long_ago(store, latest)
                    if not closed:
                        store.bind_session(session, latest['id'], root)
                        return latest
                    with store.db:
                        store._event(latest['id'], 'continuation_declined', {
                            'session': session, 'closed_at': closed, 'layer': 'context',
                            'reason': 'its sessions were closed more than %d hours ago; a new terminal now starts its '
                                      'own task' % (CLOSED_TASK_TTL // 3600)})
        except RuntimeError:
            busy = True
    if not busy:
        store.bind_session(session, NO_TASK, root)       # nothing to inherit now, so nothing later either
    return None  # this session starts its own task


def _head(root):
    try:
        result = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=5)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def parse_checks(values):
    commands = []
    for value in values or []:
        argv = json.loads(value) if isinstance(value, str) else value
        if (not isinstance(argv, list) or not argv or len(argv) > 100
                or any(not isinstance(v, str) or '\0' in v or len(v) > 8000 for v in argv) or not argv[0].strip()):
            raise ValueError('Each --check must be a nonempty JSON array of command arguments')
        commands.append(argv)
    if len(commands) > 12:
        raise ValueError('At most 12 fixed checks are supported')
    return commands


def create(store, root, prompt, host, session=None, checks=(), done=None, max_turns=8, draft=False, context=()):
    """Create the ledger for a session that already exists; no clone, no model call.

    draft: Orbit is unsure the prompt asks for work; the executor confirms it with `done`, or it closes by itself
    at the end of the turn when nothing changed. context: the user's earlier prompts in this session, so that a
    follow-up ("fix it") can be understood by the executor after a fresh start and by the reviewer."""
    if host not in ('codex', 'claude'):
        raise ValueError('Host must be claude or codex')
    root, is_git = project_root(root)
    if not is_git:
        raise ValueError('Orbit attaches to a Git repository root; initialise one first: ' + str(root))
    prompt = (prompt or '').strip()
    if not prompt or len(prompt) > 24000:
        raise ValueError('Supply a request of 1–24000 characters')
    commands = parse_checks(checks)
    previous = store.attached(str(root))
    task = store.create(root, host, prompt)
    data = task['data']
    data['development'] = {'source': str(root), 'base': _head(root), 'checks': commands, 'phase': 'ready',
                           'verified_tree': None,
                           'authority': "Attached to the user's own CLI session; Orbit runs the fixed checks and one independent review only"}
    data['options'] = {'model': None}
    data.update(mode='attached', host=host, done_evidence={}, prompts=[{'at': now(), 'text': prompt[:600], 'session': session}],
                briefs={'served': 0, 'last_at': None}, verification_pending=False,
                session_ids=[session] if session else [], attached_at=now(), previous_task=previous,
                context_prompts=[_one_line(c, 300) for c in context][-3:])
    if draft:
        data['draft'] = {'at': now(), 'marks': workspace_marks(root)}
    store.save(task, 'received', 'options_recorded', data['options'])
    from .simple_loop import initialize
    initialize(store, task, done, max_turns)
    task['data']['development']['phase'] = 'ready'
    store.save(task, 'working', 'attached', {'workspace': str(root), 'host': host, 'session': session, 'checks': len(commands),
                                             'draft': bool(draft), 'context': len(task['data']['context_prompts'])})
    store.attach(str(root), task['id'])
    if session:
        store.bind_session(session, task['id'], root)
    return task


def move_session(store, session, since=None, also=(), apply=False):
    """Move a session's requests off a task it was bound to by mistake onto a task of its own.

    Observed 2026-11-05: a session that had taken the harness task over at its start sat idle overnight; the next
    morning its unrelated product requests were recorded as corrections of the harness task (fixed since, but the
    ledger keeps what happened). This undoes such a binding: the session's prompts (and those of `also`, e.g. the
    session before a /clear in the same pane) from `since` on, the corrections they made, and the checkpoints that
    session wrote go to a new task, which the session is bound to. The old task keeps a record of what moved.
    Without `apply` it only reports what it would move."""
    binding = store.session_task(session)
    if not binding or not binding['task_id']:
        raise ValueError('Session %s is not bound to a task' % session)
    old = store.get(binding['task_id'])
    sessions = {session} | set(also or ())
    since = since or ''
    data = old['data']
    moved = [p for p in data.get('prompts') or [] if p.get('session') in sessions and p.get('at', '') >= since]
    first = next((p for p in moved if p.get('kind') in ('requirement', 'unsure')), None)
    if first is None:
        raise ValueError('Nothing to move: no request of %s on task %s%s' % (
            ', '.join(sorted(sessions)), old['id'], ' since ' + since if since else ''))
    texts = {p['text'] for p in moved}
    feedback = [f for f in data.get('feedback') or [] if f.get('at', '') >= since and f.get('text', '')[:600] in texts]
    checkpoints = [c for c in data.get('checkpoints') or [] if c.get('session') in sessions and c.get('at', '') >= since]
    pending = data.get('requirements_pending') or {}
    plan = {'from': old['id'], 'session': session, 'also': sorted(set(also or ())), 'since': since or None,
            'request': first['text'][:200], 'prompts': len(moved), 'corrections': len(feedback),
            'checkpoints': len(checkpoints),
            'pending_dropped': bool(pending and pending.get('at', '') >= since and pending.get('text', '')[:600] in texts),  # moved: recount
            'moved': [{'at': p['at'], 'session': p.get('session'), 'kind': p.get('kind'), 'text': p['text'][:120]} for p in moved],
            'applied': False}
    if not apply:
        return plan
    keys = {(p['at'], p.get('session')) for p in moved}
    others = [p['text'][:600] for p in moved if p is not first]
    request = next((f['text'] for f in feedback if f.get('text', '')[:600] == first['text']), first['text'])  # whole, not 600
    new = create(store, old['workspace'], request, old['data'].get('host') or old['provider'], session, context=others[:8])
    with store.db:
        for other in sorted(sessions - {session}):        # a later --resume of those finds the new task; ended stays
            store.db.execute('UPDATE session_tasks SET task_id=?, workspace=? WHERE session=? AND task_id=?',
                             (new['id'], new['workspace'], other, old['id']))
    with store.lock('task:' + new['id']):
        fresh = store.get(new['id'])
        fresh['data']['prompts'] = [dict(p) for p in moved]
        fresh['data']['feedback'] = [dict(f) for f in feedback if f.get('text', '')[:600] != first['text'][:600]]
        fresh['data']['checkpoints'] = [dict(c) for c in checkpoints]
        fresh['data']['session_ids'] = sorted(sessions)
        fresh['data']['moved_from'] = {'task': old['id'], 'at': now(), 'sessions': sorted(sessions), 'since': since or None}
        store.save(fresh, fresh['status'], 'prompts_moved_in', {'from': old['id'], 'count': len(moved), 'layer': 'context'})
    with store.lock('task:' + old['id']):
        old = store.get(old['id'])
        data = old['data']
        data['moved_prompts'] = (data.get('moved_prompts') or []) + [
            dict(p, moved_to=new['id']) for p in data.get('prompts') or [] if (p['at'], p.get('session')) in keys]
        data['prompts'] = [p for p in data.get('prompts') or [] if (p['at'], p.get('session')) not in keys]
        moved_feedback = {(f.get('at'), f.get('text')) for f in feedback}
        data['feedback'] = [f for f in data.get('feedback') or [] if (f.get('at'), f.get('text')) not in moved_feedback]
        moved_checkpoints = {(c.get('at'), c.get('session')) for c in checkpoints}
        data['checkpoints'] = [c for c in data.get('checkpoints') or [] if (c.get('at'), c.get('session')) not in moved_checkpoints]
        data['session_ids'] = [s for s in data.get('session_ids') or [] if s not in sessions]
        if plan['pending_dropped']:
            # The pending change counted every request since the last revision; the ones that stayed still count.
            revised = ((data.get('done_history') or [{}])[-1].get('at') or (data.get('done_fixed') or {}).get('at') or '')
            rest = [f for f in data['feedback'] if f.get('kind') in ('requirement', 'unsure') and f.get('at', '') > revised]
            if rest:
                data['requirements_pending'] = dict(data['requirements_pending'], at=rest[-1]['at'],
                                                    text=rest[-1]['text'][:600], count=len(rest))
            else:
                data.pop('requirements_pending', None)
        state = data.get('handoff_state') or {}
        if state.get('state') == 'adopted' and state.get('adopted_by') in sessions:
            state.update(state='released', released_at=now(), released_from=state['adopted_by'])
        store.save(old, old['status'], 'prompts_moved_out', {'to': new['id'], 'count': len(moved), 'session': session,
                                                             'since': since or None, 'layer': 'context'})
    return dict(plan, to=new['id'], applied=True)


def detach(store, root=None, task_id=None):
    if task_id:
        task = store.get(task_id)
        root = Path(task['workspace'])
    else:
        root, _ = project_root(root)
        task = current_task(store, root)
    store.detach(str(root))
    if task and task['status'] not in CLOSED:
        with store.lock('task:' + task['id']):
            task = store.get(task['id'])
            task['data'].update(reason='Detached by the user; the ledger is kept.', reason_code='detached', verification_pending=False)
            task['data']['development']['phase'] = 'ready'
            store.save(task, 'stalled', 'detached', {'workspace': str(root)})
    return {'workspace': str(root), 'task': task['id'] if task else None}


def record_prompt(store, task, text, session=None):
    """Keep the conversation in the ledger. A requirement change binds the review and must revise the goals;
    a question or a go-ahead is only recorded. If the worker owns the task this instant, the prompt is queued."""
    text = (text or '').strip()
    if not text:
        return task
    try:
        with store.lock('task:' + task['id']):
            task = store.get(task['id'])
            _apply_prompt(store, task, text, session)
    except RuntimeError:
        store.enqueue(task['id'], text, None)  # applied by drain_inbox at the next hook, claim or review end
    return store.get(task['id'])


def verification_progress(store, task):
    """Read-only distinction between a running review and the queue in front of it."""
    data = task['data']
    if not data.get('verification_pending'):
        return None
    if store.locked('task:' + task['id']):
        state = 'reviewing' if task['status'] == 'verifying' else 'checking'
        reason = 'Independent review is running.' if state == 'reviewing' else 'The verification task is executing.'
    elif data.get('requirements_pending'):
        state, reason = 'stale_claim', 'The request changed; the old completion claim must yield to unfinished work.'
    elif data.get('retry_at') and data['retry_at'] > time.time():
        state, reason = 'retry_wait', data.get('reason') or 'Verification is waiting for its scheduled retry.'
    elif store.locked('workspace:' + task['workspace']):
        state, reason = 'waiting_workspace', 'Verification is queued behind another task holding this workspace.'
    elif not store.locked('worker'):
        state, reason = 'worker_stopped', 'Verification is queued but no worker is running; supervision will restart it.'
    else:
        state, reason = 'queued', 'Verification is queued; the worker has not started this task.'
    return {'state': state, 'reason': reason}


def reconcile_verification(store, task_id):
    """Recover an invalidated queued claim without needing the executor to repair it."""
    with store.lock('task:' + task_id):
        task = store.get(task_id)
        if task['data'].get('requirements_pending') and invalidate_verification(task['data']):
            store.save(task, 'working', 'resumed', {'because': 'requirements_changed'})
        return task


def invalidate_verification(data):
    """A queued claim cannot keep new work waiting behind yesterday's review."""
    if not data.get('verification_pending'):
        return False
    data['verification_pending'] = False
    data.pop('checks_done_for', None)
    data['development']['phase'] = 'ready'
    if data.get('executor_result'):
        data['executor_result']['finished'] = False
    data.update(reason='The completion claim is stale; continue the changed work and claim again.',
                reason_code='requirements_changed')
    data['objective_progress'] = {'remaining': ['Review the changed requirements and continue the unfinished work.'],
                                 'next_action': 'Revise the goals and continue work before claiming completion.',
                                 'source': 'runtime'}
    return True


def _apply_prompt(store, task, text, session=None):
    from . import requirements
    data = task['data']
    prompts = data.setdefault('prompts', [])
    kind = requirements.classify(text, learned(store))
    if kind == 'system':
        return  # a host notification, not the user's words
    prompts.append({'at': now(), 'text': text[:600], 'session': session, 'kind': kind})
    del prompts[:-30]
    if session:
        sessions = data.setdefault('session_ids', [])
        if session not in sessions:
            sessions.append(session)
            del sessions[:-20]
    opened = data.get('round')
    if opened and not opened.get('goal') and kind in ('requirement', 'unsure'):
        opened['goal'] = text[:600]                      # a round taken back with `continue`: its first request
    if kind in ('requirement', 'unsure') or task['status'] == 'needs_input':
        data.setdefault('feedback', []).append({'text': text[:4000], 'revision': task['revision'], 'message_id': None,
                                                 'at': now(), 'source': 'prompt', 'kind': kind})
    if kind != 'question':
        data.pop('asked_while_waiting', None)            # an answer, an order or a go-ahead settles what was asked
        if kind != 'agent':
            for ask in open_asks(data):                  # …and frees the items the question held
                ask.update(answered_at=now(), answer=text[:300])
    status = task['status']
    if task['status'] == 'needs_input':
        if kind == 'question':
            # The user asked something while the task waited for their answer. The task works again (a question can
            # carry the answer), but the turn that only answers it ends waiting on the same question (restore_waiting).
            # Observed 2026-11-10 05:37Z: waiting on "top up Bright Data", the user asked where the money went; the
            # session answered and stopped, and the Stop was sent back as "stopped before the work was finished".
            data['asked_while_waiting'] = {'at': now(), 'reason_code': data.get('reason_code') or 'question',
                                           'question': data.get('reason') or (data.get('executor_result') or {}).get('question') or ''}
        data.update(reason='', reason_code='', verification_pending=False)
        data['development']['phase'] = 'ready'
        data['resumes'].append({'turn': data.get('turns', 0), 'because': 'feedback', 'sent': [text[:600]]})
        status = 'working'
    if kind in ('requirement', 'unsure') and data.get('done_fixed'):
        requirements.mark_pending(data, text, 'prompt', unsure=kind == 'unsure')
        if invalidate_verification(data):
            status = 'working'
        store.save(task, status, 'requirement_added', {'chars': len(text), 'session': session, 'rev': data.get('done_rev') or 0,
                                                       'text': text[:200], 'layer': 'control'})
    elif status != task['status']:
        store.save(task, status, 'feedback_applied', {'source': 'prompt', 'chars': len(text)})
    else:
        store.save(task, status, 'prompt_recorded', {'chars': len(text), 'session': session, 'kind': kind})


def restore_waiting(store, task):
    """At a Stop: a turn that only answered the question the user asked while the task waited for them returns the
    task to waiting on the question it had. Work recorded since (evidence, a claim, a revision of the items, a changed
    request) means the question became work: the task stays managed as before. Returns True when restored."""
    if not task['data'].get('asked_while_waiting'):
        return False
    from .simple_loop import stop_for_input
    with store.lock('task:' + task['id']):
        task = store.get(task['id'])
        data = task['data']
        asked = data.pop('asked_while_waiting', None)
        if not asked:
            return False
        since = asked.get('at') or ''
        worked = (task['status'] != 'working' or data.get('requirements_pending') or data.get('verification_pending')
                  or (data.get('claimed_at') or '') > since or ((data.get('done_fixed') or {}).get('at') or '') > since
                  or any((entry.get('at') or '') > since
                         for entries in (data.get('done_evidence') or {}).values() for entry in entries))
        if worked or not asked.get('question'):
            store.save(task, task['status'], 'waiting_settled', {'by': 'work' if worked else 'no_question', 'layer': 'control'})
            return False
        stop_for_input(store, task, asked['question'], asked.get('reason_code') or 'question')
        return True


def drain_inbox(store, task):
    """Apply prompts that arrived while the task was busy, in order. Returns the fresh task."""
    queued = store.inbox(task['id'])
    if not queued:
        return task
    try:
        with store.lock('task:' + task['id']):
            current = store.get(task['id'])
            for message in queued:
                _apply_prompt(store, current, message['text'], None)
                current = store.get(task['id'])
            with store.db:
                for message in queued:
                    store.db.execute('UPDATE inbox SET consumed=1 WHERE id=? AND task_id=?', (message['id'], task['id']))
            return store.get(task['id'])
    except RuntimeError:
        return task


def cli_feedback(store, task_id, text):
    """A correction typed on the command line. In an attached session the executor's own shell can run this,
    so it is recorded as source 'cli' and the reviewer weighs it as a claim; the user's prompts are source 'prompt'."""
    text = (text or '').strip()
    if not text or len(text) > 24000:
        raise ValueError('Feedback must be nonempty and at most 24000 characters')
    with store.lock('task:' + task_id):
        task = store.get(task_id)
        data = task['data']
        data.setdefault('feedback', []).append({'text': text[:4000], 'revision': task['revision'], 'message_id': None,
                                                 'at': now(), 'source': 'cli'})
        status = task['status']
        if status == 'needs_input':
            data.update(reason='', reason_code='', verification_pending=False)
            data['development']['phase'] = 'ready'
            status = 'working'
        store.save(task, status, 'feedback_applied', {'source': 'cli', 'chars': len(text)})
    return store.get(task_id)


def set_done(store, task_id, texts, origin='executor', add=False, keep=False, checks=(), drop=(), replace=(), goal=None,
             because=None, rewrite=False):
    """Write a revision of the result goals (D items) and verification goals (fixed checks, append-only).

    drop: open IDs the user withdrew (allowed only while the user's change is pending) · replace: (ID, text) pairs
    superseded by a new item · goal: the current objective in one line. Every reduction is reviewed."""
    commands = parse_checks(checks)
    task = drain_inbox(store, store.get(task_id))
    with store.lock('task:' + task_id):
        task = store.get(task_id)
        if task['data'].get('mode') != 'attached':
            raise ValueError('done applies to attached tasks; use feedback --done for managed tasks')
        if task['status'] in CLOSED:
            raise ValueError('This task is closed (' + task['status'] + '); attach a new request first')
        _revise(store, task, texts, origin, add, keep, commands, drop, replace, goal, because, rewrite)
    return store.get(task_id)


def _revise(store, task, texts, origin='executor', add=False, keep=False, commands=(), drop=(), replace=(), goal=None,
            because=None, rewrite=False):
    """The revision itself, for a caller that holds the task lock (set_done, and claim when it settles the list)."""
    from . import requirements
    task_id = task['id']
    data = task['data']
    pending = dict(data.get('requirements_pending') or {})
    draft = data.pop('draft', None)
    changes = []
    if goal is not None:
        requirements.set_objective(data, goal, origin)
        changes.append('objective')
    for item_id in drop or ():
        requirements.drop(data, item_id, because, origin)
        changes.append('dropped ' + item_id)
    for item_id, text in replace or ():
        row = requirements.replace(data, item_id, text, origin, because)
        changes.append('replaced %s by %s' % tuple(row['ids']))
    row = requirements.revise(data, list(texts), origin, add=add, keep=keep, checks=commands, because=because,
                              changes=changes, rewrite=rewrite)
    if draft:
        remember_label(store, task_id, task['prompt'], 'change', origin)  # the executor confirmed the work
    if pending.get('unsure'):
        remember_label(store, task_id, pending['text'], 'no_change' if row['kept'] else 'change', origin)
    if commands:
        data['development']['verified_tree'] = None  # new checks run at the next claim
    kind = 'done_kept' if row['kept'] else 'goal_fixed'
    status = 'working' if not row['kept'] and invalidate_verification(data) else task['status']
    store.save(task, status, kind, {'done': data['done'], 'origin': origin, 'rev': row['rev'],
                                            'added': row['added'], 'checks_added': row['checks_added'], 'because': row['because'][:200]})
    return row


REVIEW_HINT = ('the reviewer runs sandboxed (no network, Docker, services or this ledger) and cannot check a note: '
               'record a command Orbit runs itself — its output reaches the reviewer')


def evidence_hints(entry):
    """What to tell the executor right after recording, on stdout where it reads (2026-11-08: a stderr-only warning
    was filtered away; four items came back unclear, one command had run in the wrong folder and exited 2)."""
    hints = []
    if entry.get('kind') == 'note':
        hints.append('note only — ' + REVIEW_HINT + ": --command '[\"…\"]' [--cwd DIR]")
    if entry.get('kind') == 'command' and entry.get('exit_code') not in (0, None):
        hints.append('the command exited %s in %s — evidence of a failure, not of the item; fix it or pass --cwd DIR '
                     'if it belongs to another folder' % (entry.get('exit_code'), entry.get('cwd') or 'the workspace'))
    return hints


def record_evidence(store, task_id, item_id, note=None, command=None, file=None, by=None, cwd=None):
    with store.lock('task:' + task_id):
        task = store.get(task_id)
        data = task['data']
        if data.get('mode') != 'attached':
            raise ValueError('evidence applies to attached tasks')
        ids = [d['id'] for d in data.get('done') or []] + [d['id'] for d in data.get('done_closed') or []]
        if item_id not in ids:   # a closed item takes evidence too: the argument for reopening it, or for its withdrawal
            raise ValueError('Unknown completion item ' + item_id + '; known: ' + ', '.join(ids))
        if item_id.startswith('C'):
            raise ValueError('Fixed checks are run by Orbit; record evidence for D items or G0')
        entry = {'at': now(), 'kind': 'note', 'note': (note or '')[:2000], 'by': by or data.get('host')}
        root = Path(task['workspace']).resolve()
        run_in = root
        if cwd:
            run_in = Path(cwd).expanduser().resolve()
            if not run_in.is_dir():
                raise ValueError('--cwd must be an existing folder: ' + str(cwd))
        if command:
            argv = parse_checks([command])[0]
            started = time.monotonic()
            try:
                result = subprocess.run(argv, cwd=str(run_in), stdin=subprocess.DEVNULL, capture_output=True)
                output = (result.stdout + result.stderr).decode('utf-8', 'replace')
                code = result.returncode
            except OSError as error:
                output, code = str(error), 127
            entry.update(kind='command', argv=argv, exit_code=code, output_tail=output[-4000:], runner='orbit',
                         output_truncated=len(output) > 4000, seconds=round(time.monotonic() - started, 3))
            if run_in != root:
                entry['cwd'] = str(run_in)
        if file:
            target = (root / file).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                raise ValueError('Evidence file must be a regular file inside the workspace: %s — for a file kept '
                                 'elsewhere, let Orbit read it: --command \'["cat", "%s"]\'' % (file, file))
            digest = hashlib.sha256()
            size = 0
            with target.open('rb') as stream:
                for chunk in iter(lambda: stream.read(65536), b''):
                    digest.update(chunk)
                    size += len(chunk)
            entry.update(kind='file' if entry['kind'] == 'note' else entry['kind'], path=str(target.relative_to(root)),
                         sha256=digest.hexdigest(), size=size)
        if entry['kind'] == 'note' and not entry['note']:
            raise ValueError('Give a note, a command or a file')
        rows = data.setdefault('done_evidence', {}).setdefault(item_id, [])
        rows.append(entry)
        del rows[:-20]
        ok = entry.get('exit_code') in (None, 0)
        store.save(task, task['status'], 'evidence_recorded',
                   {'id': item_id, 'kind': entry['kind'], 'ok': ok, 'exit_code': entry.get('exit_code'), 'layer': 'evidence'})
    return entry


def blind_items(task):
    """Open D items whose every piece of evidence is a note: nothing Orbit ran itself, no file.

    The reviewer runs in a sandbox and cannot look at this machine, so a note alone came back `unclear` — 82 of 162
    item verdicts on 2026-11-04..08, most citing "only the executor's record" or the sandbox. Said at claim time,
    the executor can still record a command Orbit runs (its output reaches the reviewer as a host observation)."""
    data = task['data']
    met = __import__('harness.requirements', fromlist=['last_met']).last_met(data)
    found = []
    for item in data.get('done') or []:
        if not item['id'].startswith('D') or item['id'] in met:
            continue
        rows = (data.get('done_evidence') or {}).get(item['id']) or []
        if rows and all(r.get('kind') == 'note' for r in rows):
            found.append(item['id'])
    return found


def claim(store, task_id, summary='', remaining=(), question='', settle=None, concepts=(), blocks=None, require_blocks=False):
    """The executor's completion claim. Checks run now; the independent review is queued (or run with wait).

    settle: {'add': [texts]} or {'keep': 'why'} — the list revision a changed request needs, made under the same
    lock as the claim, so a request arriving in between waits in the inbox instead of splitting the two (a refused
    claim then changes nothing: every refusal comes before the revision)."""
    from .simple_loop import stop_for_input
    drain_inbox(store, store.get(task_id))
    with store.lock('task:' + task_id):
        task = store.get(task_id)
        data = task['data']
        if data.get('mode') != 'attached':
            raise ValueError('claim applies to attached tasks')
        if task['status'] in CLOSED:
            raise ValueError('This task is closed (' + task['status'] + '); attach a new request first')
        if settle:
            added = [t for t in settle.get('add') or [] if t.strip()]
            why = (settle.get('keep') or '').strip()
            if not added and not why:
                raise ValueError('--keep needs the reason the current items still cover the change')
            _revise(store, task, added, add=bool(added), keep=not added, because=why or None)
            task = store.get(task_id)
            data = task['data']
        from . import followup
        followup.record(data, list(concepts or ()), 'question' if question.strip() else 'completion',
                        about=question.strip() or summary)
        remaining = [r.strip() for r in remaining if r and r.strip()]
        pending = data.get('requirements_pending')
        if pending and not remaining and not question.strip():
            raise ValueError('The request changed after completion definitions rev %s: "%s". Revise the result and verification goals '
                             'first (cosmos-orbit done %s --add \'…\' [--check …]) or confirm they still cover it (cosmos-orbit done %s --keep). '
                             'In one step: cosmos-orbit claim %s --summary \'…\' --keep \'why the items still cover it\' (or --add \'D…\').'
                             % (pending.get('rev') or 0, pending['text'][:200], task_id, task_id, task_id))
        answer = {'summary': (summary or '')[:4000], 'finished': not remaining and not question.strip(),
                  'remaining': remaining, 'question': question.strip(), 'done_proposed': []}
        data['executor_result'] = answer
        data['claimed_at'] = now()
        data['last_summary'] = answer['summary']
        data.setdefault('presentation', {})['summary'] = answer['summary']
        data['turns'] = data.get('turns', 0) + 1
        data['attempt'] = data['turns']
        data.update(reason='', reason_code='')
        if answer['question']:
            data['verification_pending'] = False
            # A question holds only the items it is about (2026-11-30..12-07: 86 stops waited for the user, the whole
            # task each time, while other items could go on; one Codex task asked the same live-device question 7
            # times and the user typed "왜 하다가 멈춰 있는 거야?"). Which items it holds is the executor's to say.
            still = [i for i in open_items(data) if i not in held_items(data)]
            if blocks is None and still and require_blocks:   # the CLI, which sessions call, always asks
                raise ValueError('Which open items need this answer? Open: %s. Run again with --blocks D… (the others go on '
                                 'while the user is asked; they are told now) or --blocks all (nothing can go on without it).'
                                 % ' '.join(still))
            held = _blocks(data, blocks) if blocks is not None else (list(still) or ['all'])
            free = [i for i in still if i not in held]
            same = next((a for a in open_asks(data) if same_question(a['text'], answer['question'])), None)
            if same:                                     # asked before and not answered: not a new question
                held = sorted(set(same.get('blocks') or []) | set(held), key=lambda i: (i == 'all', i))
                same.update(blocks=held, repeated_at=now(), repeats=same.get('repeats', 0) + 1)
                free = [i for i in still if i not in held]
                with store.db:
                    store._event(task_id, 'question_repeated', {'first_at': same['at'], 'repeats': same['repeats'],
                                                                'layer': 'control'})
            else:
                data.setdefault('asks', []).append({'at': now(), 'text': answer['question'][:1000], 'blocks': held,
                                                    'session': (data.get('context_live') or {}).get('session')})
                del data['asks'][:-20]
            if free:
                data['objective_progress'] = {'remaining': remaining, 'next_action': 'Continue ' + ' '.join(free)
                                              + ' while the user is asked: ' + answer['question'][:300],
                                              'source': 'executor_report'}
                data['development']['phase'] = 'ready'
                store.save(task, 'working', 'question_recorded', {'blocks': held, 'continues': free, 'layer': 'control'})
                return task
            data['objective_progress'] = {'remaining': remaining, 'next_action': answer['question'], 'source': 'executor_report'}
            store.save(task, task['status'], 'claimed', {'finished': False, 'question': True})
            stop_for_input(store, task, answer['question'])
            return task
        if not answer['finished']:
            data['verification_pending'] = False
            data['development']['phase'] = 'ready'
            data['objective_progress'] = {'remaining': remaining, 'next_action': '\n'.join(remaining), 'source': 'executor_report'}
            store.save(task, 'working', 'claimed', {'finished': False, 'remaining': remaining})
            return task
        data['verification_pending'] = True
        data['objective_progress'] = {'remaining': [], 'next_action': '', 'source': 'executor_report'}
        data['development']['phase'] = 'checking'
        data.pop('verification_only', None)
        data.pop('retry_at', None)
        data['retry_count'] = 0
        store.save(task, 'checking', 'claimed', {'finished': True, 'turn': data['turns']})
    return task


def run_verification(engine, task_id, checks_only=False):
    """Fixed checks, then (unless checks_only) one fresh-context review. Callers hold no locks."""
    from . import recovery, verifier
    from .development import check
    from .simple_loop import stop_for_input
    store = engine.store
    # Recover stale queued claims before competing for a shared workspace lease.
    initial = reconcile_verification(store, task_id)
    if not initial['data'].get('verification_pending'):
        return initial
    with store.lock('task:' + task_id) as task_lease, store.lock('workspace:' + initial['workspace']) as workspace_lease:
        leases = (task_lease, workspace_lease)
        task = store.get(task_id)
        data = task['data']
        if not data.get('verification_pending') or task['status'] in CLOSED or not recovery.due(task):
            return task
        if data.get('requirements_pending') and invalidate_verification(data):
            store.save(task, 'working', 'resumed', {'because': 'requirements_changed'})
            return task
        try:
            from .development import evidence_current
            if data.get('checks_done_for') != data.get('turns') or not evidence_current(task):
                data['development']['phase'] = 'checking'
                data['checks_done_for'] = data.get('turns')
                store.save(task, 'checking', 'verification_requested', {'turn': data.get('turns', 0)})
                engine.notify('checking', task_id)
                check(store, task, leases, simplified=True)
                data = task['data']
            if not verifier.fixed_checks(task):
                failed = [row for row in data['evidence'] if not row['passed']]
                sent = ['Failed ' + row['path'] + ' (exit ' + str(row['exit_code']) + '): ' + ' '.join(row['argv']) for row in failed]
                sent.append('\n'.join(row['output_tail'] for row in failed)[-4000:])
                data['resumes'].append({'turn': data['turns'], 'because': 'checks_failed', 'sent': sent})
                data.update(verification_pending=False, reason='\n'.join(sent)[:2000], reason_code='checks_failed',
                            last_checks_failed_at=now())
                data['objective_progress'] = {'remaining': sent[:1], 'next_action': 'Fix the failing fixed check, then claim again.', 'source': 'runtime'}
                data['development']['phase'] = 'ready'
                data.pop('checks_done_for', None)
                store.save(task, 'working', 'resumed', {'because': 'checks_failed', 'sent': sent, 'turn': data['turns']})
                return task
            if checks_only:
                return task
            data['development']['phase'] = 'verifying'
            try:
                verdict = verifier.evaluate(engine, task, leases)
            except ValueError as error:
                task = store.get(task_id)
                data = task['data']
                data.update(verification_pending=False)
                data['development']['phase'] = 'ready'
                data.pop('checks_done_for', None)
                why = getattr(error, 'why', None)
                found = getattr(error, 'verdict', None) or {}
                # Background jobs this review held to what they changed: the next review holds them to names only.
                verifier.excuse_background(data, getattr(error, 'excuse', ()))
                sent = [row['id'] + ': ' + row['status'] + ' ' + '; '.join(row['evidence'])
                        for row in found.get('items') or [] if row['status'] != 'met'] + (found.get('missing') or []) + (found.get('fix') or [])
                if why in ('own_files', 'own_files_before') and not data.get('requirements_pending'):
                    # The review passed on the claimed state, but this task's session kept changing files during it;
                    # or it changed them after the checks, before the review began: no review ran, nothing to ask.
                    if data.get('executor_result'):
                        data['executor_result']['finished'] = False
                    said = (('This task\'s session changed files after the checks ran, before the review began; '
                             'claim again so the current state is reviewed.') if why == 'own_files_before' else
                            ('The review passed on the state you claimed, but this task\'s session changed files '
                             'during it; claim again so the current state is reviewed.'))
                    data.update(reason=said + verifier.blame_text(found), reason_code='changed_during_review')
                    store.save(task, 'working', 'resumed', dict({'because': 'changed_during_review', 'turn': data.get('turns', 0)},
                               **{key: found[key] for key in ('moved_paths', 'blamed_on') if found.get(key)}))
                    return task
                if data.get('requirements_pending') or 'changed during verification' in str(error):
                    # The binding moved under the review (a new requirement or correction): back to work, not a question.
                    # What the reviewer found unmet still holds; it is delivered with the change, never dropped.
                    data.update(reason='The request changed during the review; revise the goals and claim again.'
                                       + (' The review also found: ' + ' · '.join(sent) if sent else ''), reason_code='requirements_changed')
                    if sent:
                        data['resumes'].append({'turn': data.get('turns', 0), 'because': 'requirements_changed', 'sent': sent})
                        data['objective_progress'] = {'remaining': sent, 'next_action': 'Revise the goals for the changed '
                                                      'request and address what the review found, then claim again.', 'source': 'runtime'}
                    store.save(task, 'working', 'resumed', {'because': 'requirements_changed', 'why': why, 'sent': sent,
                                                            'turn': data.get('turns', 0)})
                    return task
                stop_for_input(store, task, str(error), data.get('reason_code') or 'verifier_rejected')
                return task
            data = task['data']
            data['development']['phase'] = 'ready'
            data.update(verification_pending=False)
            data.pop('checks_done_for', None)
            from .requirements import classify, mark_pending
            arrived = [m for m in store.inbox(task_id) if classify(m['text']) == 'requirement']
            if verdict['outcome'] == 'verified' and arrived:
                for message in store.inbox(task_id):
                    _apply_prompt(store, task, message['text'], None)
                    task = store.get(task_id)
                with store.db:
                    store.db.execute('UPDATE inbox SET consumed=1 WHERE task_id=?', (task_id,))
                data = task['data']
                data.update(reason='The request changed during the review; revise the goals and claim again.', reason_code='requirements_changed')
                store.save(task, 'working', 'resumed', {'because': 'requirements_changed', 'turn': data.get('turns', 0)})
                return task
            if verdict['outcome'] == 'verified':
                data.update(reason='', reason_code='')
                data['objective_progress'] = {'remaining': [], 'next_action': '', 'source': 'runtime'}
                from .rounds import complete as complete_round
                finished = complete_round(data, task)            # the round is fixed complete; an offer opens
                store.save(task, 'verified', 'completion_verified', {'turn': data['turns'], 'round': finished['n'],
                                                                     'items': finished['items']})
                engine.notify('verified', task_id)
                if data.get('memory', {}).get('mode') in ('brain', 'both'):
                    from .memory import enqueue_checkpoint, flush
                    enqueue_checkpoint(store, task)
                    flush(store, task, leases)
                return task
            if verdict['outcome'] == 'needs_input':
                stop_for_input(store, task, verdict['question'] or 'Review scope departure: ' + '; '.join(verdict['extra']),
                               'scope_drift' if verdict['extra'] else 'question')
                return task
            sent = [row['id'] + ': ' + row['status'] + ' ' + '; '.join(row['evidence'])
                    for row in verdict['items'] if row['status'] != 'met'] + verdict['missing'] + verdict['fix']
            sent += [row['id'] + ': reopened ' + '; '.join(row['evidence']) for row in verdict.get('reopen') or []]
            applied = verdict.get('applied') or {}
            reopened = [i for i in applied.get('reopened') or [] if i not in {r['id'] for r in verdict.get('reopen') or []}]
            sent += [i + ': withdrawal not supported — the item is open again' for i in reopened]
            data['resumes'].append({'turn': data['turns'], 'because': 'verdict', 'sent': sent})
            data.update(reason='\n'.join(sent)[:2000], reason_code='unmet')
            data['objective_progress'] = {'remaining': sent, 'next_action': 'Address the unmet items, record evidence, then claim again.', 'source': 'runtime'}
            store.save(task, 'working', 'resumed', {'because': 'verdict', 'sent': sent, 'turn': data['turns']})
            return task
        except recovery.ProviderFailure as error:
            task = store.get(task_id)
            if error.metadata:
                recovery.record_metadata(store, task, error.metadata, 'verifying')
            task['data'].pop('active_call', None)
            task['data']['development']['phase'] = 'checking'
            recovery.defer(store, task, error)
            if task['status'] == 'needs_input':
                task['data']['verification_pending'] = False
                store.save(task, 'needs_input', 'needs_input', {'question': str(error), 'reason': 'provider_failure'})
            return task
        except (ValueError, OSError) as error:
            task = store.get(task_id)
            task['data'].update(verification_pending=False)
            task['data']['development']['phase'] = 'ready'
            task['data'].pop('checks_done_for', None)
            stop_for_input(store, task, str(error), 'check_error')
            return task


# ---------------------------------------------------------------- brief

def _one_line(text, limit):
    return re.sub(r'\s+', ' ', str(text or '')).strip()[:limit]


def _epoch(stamp):
    import datetime
    try:
        return datetime.datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _local(stamp, with_date=True):
    """Ledger stamps are UTC ISO; people read local wall-clock time."""
    import datetime
    try:
        moment = datetime.datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).astimezone()
        return moment.strftime('%Y-%m-%d %H:%M' if with_date else '%H:%M')
    except (ValueError, TypeError):
        return str(stamp or '')[:16]


def brief_text(store, task, event='prompt', for_digest=False):
    data = task['data']
    prefix = orbit_command(store)
    tid = task['id']
    last = (data.get('verdicts') or [None])[-1]
    statuses = {i['id']: i for i in (last or {}).get('items', [])}
    marks = {'met': '✓', 'unmet': '✗', 'unclear': '?'}
    head = '[orbit] task %s · attached %s · status %s' % (tid, _local(data.get('attached_at') or task['created']), task['status'])
    if data.get('reason_code'):
        head += ' (' + data['reason_code'] + ')'
    if data.get('verification_pending'):
        head += ' · ' + verification_progress(store, task)['reason']
    objective = (data.get('objective') or {}).get('text')
    from .consolidate import current as current_summary, brief_lines as summary_lines
    summary = current_summary(data, task) if task['status'] not in CLOSED else None
    from .rounds import goal_line as round_line, offer_line
    by_round = round_line(data, task, _local)
    if by_round:
        # After a complete round the brief opens with the round being worked on: a fresh context reading the first
        # request as the work to do redid finished work (2026-11-12, and again 11-24 with three verified rounds).
        lines = [head, by_round + (' · OBJECTIVE: ' + _one_line(objective, 200) if objective else '')]
    elif objective:
        lines = [head, 'GOAL (current, %s): %s · ORIGINAL REQUEST (still binds): %s' % (
            _local((data.get('objective') or {}).get('at'), False), _one_line(objective, 300),
            _one_line(data.get('goal') or task['prompt'], 200))]
    else:
        # After a handoff NOW carries the current focus; the first request keeps its opening (the rest is in the ledger).
        lines = [head, 'GOAL: ' + _one_line(data.get('goal') or task['prompt'], 200 if summary else 400)]
    if data.get('draft') and task['status'] not in CLOSED:
        lines.append("DRAFT: Orbit is unsure this prompt asks for work. If it does, define the completion (that confirms "
                     "the task): %s done %s 'D1 …'. If it is only a question, just answer — the draft closes by itself "
                     "when the turn ends and nothing changed." % (prefix, tid))
    lines.extend(summary_lines(data, task, summary))
    if data.get('context_prompts'):
        lines.append('CONTEXT (the user\'s earlier prompts in this session): '
                     + ' · '.join('"' + _one_line(c, 160) + '"' for c in data['context_prompts']))
    feedback = data.get('feedback') or []
    if summary:
        # The summary already folded what lasts (KEEP) and what is current (NOW); only newer corrections are listed.
        newer = [f for f in feedback if f.get('at', '') > (summary.get('at') or '')]
        if newer:
            lines.append('CORRECTIONS since the summary (%d of %d; all of them: %s status %s): ' % (
                len(newer), len(feedback), prefix, tid) + ' · '.join(
                _local(f.get('at'), False) + ' "' + _one_line(f['text'], 160) + '"' for f in newer[-4:]))
    elif feedback:
        lines.append('CORRECTIONS (%d): ' % len(feedback) + ' · '.join(
            _local(f.get('at'), False) + ' "' + _one_line(f['text'], 160) + '"' for f in feedback[-4:]))
    done = data.get('done') or []
    evidence = data.get('done_evidence') or {}
    checks = data.get('evidence') or []
    d_items = [d for d in done if not d['id'].startswith('C') and d['id'] != 'G0']
    if d_items:
        parts = []
        for d in done:
            if d['id'] == 'G0' and d['id'] not in statuses:
                continue
            if d['id'].startswith('C'):
                index = int(d['how'].split(':')[1]) - 1
                row = checks[index] if index < len(checks) else None
                argv = data['development']['checks'][index]
                state = ('✓' if row['passed'] else '✗ exit %s' % row['exit_code']) if row else '○ not run'
                parts.append('%s %s %s' % (d['id'], state, ' '.join(argv)[:80]))
                continue
            verdict = statuses.get(d['id'])
            mark = marks.get(verdict['status'], '○') if verdict else '○'
            count = len(evidence.get(d['id']) or [])
            parts.append('%s %s%s %s' % (d['id'], mark, ' evidence %d' % count if count else '', _one_line(d['text'], 140)))
        lines.append(('DONE (rev %s): ' % data['done_rev'] if data.get('done_rev') else 'DONE: ') + ' · '.join(parts))
    closed_line = _closed_line(data)
    if closed_line:
        lines.append(closed_line)
    if not d_items and data.get('done_closed'):
        lines.append('OPEN: none — every D item is closed; G0 and the fixed checks remain. A new request adds items: '
                     "%s done %s --add 'D… '" % (prefix, tid))
    elif not d_items:
        lines.append("DONE: none yet — propose 1–12 completion definitions: %s done %s 'D1 …' 'D2 …' [--check '[\"…\"]']" % (prefix, tid))
    if data.get('requirements_pending') and task['status'] not in CLOSED and (d_items or data.get('done_closed')):
        lines.append("LIST (the goal stays, the list moves): --replace D3 'new text' · --drop D3 --because '…' · --goal '…' "
                     "(drop and goal rest on this pending change; every withdrawal is reviewed)")
    from .requirements import pending_line
    changed = pending_line(data, prefix, tid)
    if changed and task['status'] not in CLOSED:
        lines.append(changed)
    if last:
        unmet = ['%s %s — %s' % (i['id'], i['status'], _one_line('; '.join(i.get('evidence') or []), 200))
                 for i in last.get('items', []) if i.get('status') != 'met']
        verdict_line = 'LAST VERDICT (turn %s): %s' % (last.get('turn'), last.get('outcome'))
        if unmet:
            verdict_line += ' · ' + ' · '.join(unmet)
        for key in ('extra', 'missing', 'fix'):
            if last.get(key):
                verdict_line += ' · %s: %s' % (key, _one_line(' | '.join(last[key]), 300))
        if last.get('question'):
            verdict_line += ' · question: ' + _one_line(last['question'], 300)
        lines.append(verdict_line)
    if task['status'] == 'needs_input' and data.get('reason'):
        lines.append('WAITING FOR THE USER: ' + _one_line(data['reason'], 400))
    elif (data.get('asked_while_waiting') or {}).get('question'):
        lines.append('WAITING FOR THE USER, who asked a question meanwhile — answer it; unless their words settle this or '
                     'change the work, stop after answering and the task waits again: '
                     + _one_line(data['asked_while_waiting']['question'], 400))
    elif data.get('reason_code') == 'checks_failed':
        lines.append('FIXED CHECK FAILED: ' + _one_line(data.get('reason'), 600))
    elif data.get('reason_code') == 'unmet':
        lines.append('UNMET (independent review): ' + _one_line(data.get('reason'), 600))
    from .manager import brief_line
    managed = brief_line(task) if task['status'] not in CLOSED else None
    if managed:
        lines.append(managed)
    remaining = (data.get('executor_result') or {}).get('remaining') or []
    if remaining and task['status'] == 'working' and data.get('reason_code') not in ('checks_failed', 'unmet'):
        lines.append('REMAINING (your last claim): ' + _one_line(' · '.join(remaining), 400))
    if event == 'session-start' and len(data.get('prompts') or []) > 1:
        lines.append('RECENT PROMPTS: ' + ' · '.join('"' + _one_line(p['text'], 100) + '"' for p in data['prompts'][-3:]))
    from .continuity import handoff_lines
    continuity = handoff_lines(data, prefix, tid, closed=task['status'] in CLOSED, digest=for_digest)
    if for_digest:
        state = (data.get('handoff_state') or {})
        continuity = [line.split(':')[0] for line in continuity] + [str(state.get('session')) + str(state.get('state'))]
    lines.extend(continuity)
    reopened = (data.get('reopens') or [None])[-1]
    if reopened and task['status'] not in CLOSED and reopened.get('at', '') > ((data.get('done_fixed') or {}).get('at') or ''):
        lines.append('REOPENED %s (was %s, by %s): the work goes on in this task — revise the goals for the new request '
                     '(%s done %s --add \'D… \' or --keep) before claiming.' % (
                         _local(reopened['at'], False), reopened.get('from'), reopened.get('by'), prefix, tid))
    offered = offer_line(task, prefix)
    if offered:
        lines.append(offered)
    tail = []
    if task['status'] == 'verified':
        tail.append('VERIFIED. A substantial request from the session that did this work opens the next round of this task '
                    '(working, new goals and a new review); a request from another terminal starts a new task. Untouched '
                    'for 12 h, it closes.')
    elif task['status'] == 'closed':
        closed = data.get('closed') or {}
        tail.append('CLOSED %s (%s): %s A new request starts a new task. Only if the user asks to go on with this one: '
                    '%s continue %s' % (_local(closed.get('at')), closed.get('reason') or 'idle',
                                        data.get('reason') or '', prefix, tid))
    elif task['status'] == 'stalled':
        tail.append('CLOSED (%s). Attach a new request: %s attach "…"' % (data.get('reason_code') or 'stalled', prefix))
    else:
        tail.append('RECORD evidence per D item (C items are Orbit\'s fixed checks): %s evidence %s D1 --command \'["python3","-m","pytest"]\' [--cwd DIR] [--file path] [--note "…"] · '
                    'the reviewer is sandboxed and cannot check a note alone: prefer a command Orbit runs' % (prefix, tid))
        tail.append('CLAIM when done (checks run, one independent review follows): %s claim %s --summary "…" [--remaining "…"] [--concept \'term | plain words | where | impact\'] · '
                    'a D item you defined is wrong: %s done %s \'D1 …\' (G0, the original goal, always binds)' % (prefix, tid, prefix, tid))
        tail.append('Orbit never commits or pushes. Evidence must come from commands actually run; a claim without evidence is returned unmet.')
    if for_digest:
        # The user's own words are already in the session; they must not re-send the whole brief on every prompt.
        # The summary is written by this session or at its own checkpoint: a new one must not re-send the brief.
        lines = [line for line in lines if not line.startswith(('CORRECTIONS', 'REQUIREMENTS CHANGED', 'LIST (',
                                                                'NOW (', 'KEEP (', 'SHIFTS ('))]
    return _fit(lines, tail, BRIEF_LIMIT)


def _closed_line(data):
    """Closed items in one line: what is finished, what was withdrawn and whether a review accepted it."""
    closed = data.get('done_closed') or []
    if not closed:
        return None
    met = [d['id'] for d in closed if d.get('state') == 'met']
    parts = ['CLOSED %d' % len(closed)]
    if met:
        parts.append('✔ met ' + ' '.join(met))
    for d in closed:
        if d.get('state') == 'dropped':
            parts.append('− %s dropped%s' % (d['id'], '' if d.get('approved') else ' (awaiting review)'))
        elif d.get('state') == 'superseded':
            parts.append('↪ %s→%s%s' % (d['id'], d.get('replaced_by') or 'rewrite', '' if d.get('approved') else ' (awaiting review)'))
    return ' · '.join(parts)


# How much each brief line matters when the brief is full: (prefix, rank, own cap). The least important line gives way
# first; a line's length decides nothing. Before 2026-11-16 the longest line was cut first, which on a long task kept
# the oldest line (the first request) and cut the current one. More specific prefixes come first.
# The handoff summary (NOW, KEEP, SHIFTS) outranks what it was written from: the checklist's text, checkpoint notes,
# verdict details, the work the last claim left (in NOW too) and the recent prompts.
LINE_RANKS = (
    ('CARRIED OVER', 100, 1200), ('HELD REQUEST', 100, 1200),
    ('WAITING FOR THE USER', 95, 500), ('FIXED CHECK FAILED', 95, 600), ('UNMET', 95, 600),
    ('HANDOFF READY', 95, 400), ('CONTEXT (', 25, 300), ('CONTEXT ', 95, 600),
    ('NOW (', 92, 600), ('DRAFT:', 90, 600), ('CONTINUED', 88, 300), ('REOPENED', 88, 400),
    ('REQUIREMENTS CHANGED', 88, 600), ('CHECKPOINT (', 87, 500), ('KEEP (', 84, 800), ('SHIFTS (', 82, 600),
    ('CORRECTIONS', 80, 500), ('DONE', 78, 600), ('LIST (', 76, 300), ('LAST VERDICT', 65, 400), ('REMAINING', 60, 300),
    ('MANAGER', 55, 300), ('OPEN:', 45, 300), ('CLOSED', 40, 250), ('RECENT PROMPTS', 30, 300))
KEPT_RANK = 90  # lines at or above this are only shortened, never dropped


def _rank(line):
    return next(((rank, cap) for prefix, rank, cap in LINE_RANKS if line.startswith(prefix)), (50, 400))


def _fit(lines, tail, limit):
    """Keep the header and the action lines whole. When the rest does not fit: shorten lines to their own cap, least
    important first; then drop lines, least important first (the last one dropped is only shortened when that is
    enough); the most important lines are shortened last and never dropped."""
    head, middle = lines[:2], list(lines[2:])
    def size():
        return len('\n'.join(head + [m for m in middle if m] + tail))
    order = sorted(range(len(middle)), key=lambda i: (_rank(middle[i])[0], -i))
    for i in order:
        if size() <= limit:
            break
        cap = _rank(middle[i])[1]
        if len(middle[i]) > cap:
            middle[i] = middle[i][:cap - 1] + '…'
    for i in order:
        if size() <= limit:
            break
        overflow = size() - limit
        if len(middle[i]) - overflow >= 120:
            middle[i] = middle[i][:len(middle[i]) - overflow - 1] + '…'
        elif _rank(middle[i])[0] < KEPT_RANK:
            middle[i] = ''
        else:
            middle[i] = middle[i][:119] + '…' if len(middle[i]) > 120 else middle[i]
    text = '\n'.join(head + [m for m in middle if m] + tail)
    return text if len(text) <= limit else text[:limit - 1] + '…'


def brief_digest(store, task):
    return hashlib.sha256(brief_text(store, task, 'digest', for_digest=True).encode('utf-8')).hexdigest()[:16]


def serve_brief(store, task, event, session=None):
    """Full brief at session start and whenever its content changed for this session; otherwise nothing.

    A brief that is already in the session's context costs tokens on every later turn if it is repeated."""
    data = task['data']
    briefs = data.get('briefs') or {}
    digest = brief_digest(store, task)
    session = session or (data.get('context_live') or {}).get('session')
    seen = (briefs.get('digests') or {}).get(session) if session else None
    pending = (data.get('requirements_pending') or {}).get('at') or ''
    if (event == 'prompt' and session and seen == digest and not data.get('context_dropped')
            and pending and (briefs.get('pending_seen') or {}).get(session) != pending and task['status'] not in CLOSED):
        # Only the request changed: one line, not the whole brief again.
        from .requirements import pending_line
        line = '[orbit] task %s · %s' % (task['id'], pending_line(data, orbit_command(store), task['id']))
        try:
            with store.lock('task:' + task['id']):
                task = store.get(task['id'])
                briefs = task['data'].setdefault('briefs', {})
                briefs.setdefault('pending_seen', {})[session] = pending
                briefs['served_short'] = briefs.get('served_short', 0) + 1
                briefs['chars'] = briefs.get('chars', 0) + len(line)
                store.save(task, task['status'], 'brief_served', {'event': event, 'chars': len(line), 'session': session, 'short': True})
        except (RuntimeError, ValueError):
            pass
        return line
    if event == 'prompt' and session and seen == digest and not data.get('context_dropped'):
        try:
            with store.lock('task:' + task['id']):
                task = store.get(task['id'])
                task['data'].setdefault('briefs', {}).setdefault('skipped', 0)
                task['data']['briefs']['skipped'] += 1
                store.save(task, task['status'], 'brief_skipped', {'event': event, 'reason': 'unchanged'})
        except (RuntimeError, ValueError):
            pass
        return None
    text = brief_text(store, task, event)
    try:
        with store.lock('task:' + task['id']):
            task = store.get(task['id'])
            briefs = task['data'].setdefault('briefs', {'served': 0, 'last_at': None})
            briefs['served'] = briefs.get('served', 0) + 1
            briefs['chars'] = briefs.get('chars', 0) + len(text)
            briefs['last_at'] = now()
            if session:
                digests = briefs.setdefault('digests', {})
                digests[session] = digest
                briefs.setdefault('pending_seen', {})[session] = pending
                for old in list(digests)[:-20]:
                    digests.pop(old, None)
            task['data'].pop('context_dropped', None)
            store.save(task, task['status'], 'brief_served', {'event': event, 'chars': len(text), 'session': session})
    except (RuntimeError, ValueError):
        pass  # The worker may own the task during verification; the brief is still served.
    return text


# ---------------------------------------------------------------- hook entry

def hook_log(store, message):
    try:
        with (store.home / 'hooks.log').open('a', encoding='utf-8') as handle:
            handle.write(now() + ' ' + message + '\n')
    except OSError:
        pass


def handle(store, event, payload, host):
    """Return the JSON object the host expects, or None for silence. Never raises."""
    try:
        if event == 'prompt':
            # "세션 목록 보여줘": the sessions to take up, numbered; a number typed next reopens one (§restore.on_prompt).
            # Asked before anything else and wherever Orbit is on: the session asking is often a fresh one, opened
            # after a restart in the folder that holds the repositories, where no task binds it yet and the rest of
            # this hook stays silent (§hook_root).
            try:
                cwd = payload.get('cwd') or os.getcwd()
                if resolve(store, cwd)[0] == 'on' or hook_root(store, cwd, payload.get('session_id'), event,
                                                               payload.get('prompt')):
                    from .restore import on_prompt as sessions_asked
                    reply = sessions_asked(store, payload, host)
                    if reply:
                        return reply
                    # "코드모드 꺼줘" / "켜줘": Code Mode is decided when a session starts, so the session is started
                    # again the other way in its pane, with this conversation carried (§codemode).
                    from .codemode import on_prompt as code_mode_asked
                    reply = code_mode_asked(store, payload, host)
                    if reply:
                        return reply
            except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                hook_log(store, 'session list skipped: ' + repr(error)[:200])
        output = _handle(store, event, payload, host)
        if event in ('session-start', 'prompt') and not (output or {}).get('decision'):
            from .routes import capsule_note, prompt_note
            # A session a route switch started: where the session it replaces was, once, task or not, any host.
            notes = [capsule_note(store, payload.get('session_id'))]
            try:  # a fresh session in a pane the restart cut a session off in: that one first, and how to take it up
                from .restore import here_note   # (at a fresh start and once at the first prompt; restore.py)
                notes.insert(0, here_note(store, payload.get('session_id'), event, payload.get('source')))
            except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                hook_log(store, 'restore here note skipped: ' + repr(error)[:200])
            if event == 'session-start':
                try:  # started after an account switch: on the new account from the start (accounts.mark_seen)
                    from .accounts import mark_seen
                    mark_seen(store, payload.get('session_id'))
                except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                    hook_log(store, 'account mark skipped: ' + repr(error)[:200])
                try:  # the first session after a restart hears what the restart cut off, once (restore.py)
                    from .restore import notice
                    notes.append(notice(store, payload.get('session_id')))
                except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                    hook_log(store, 'restore notice skipped: ' + repr(error)[:200])
            if event == 'prompt':
                notes.append(prompt_note(store, payload, host))   # its route: the way back, or its end day
                try:  # a teammate past the handoff point, told to the lead once per crossing (teammates.py)
                    from .teammates import lead_reply
                    notes.append(lead_reply(store, payload, host))
                except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                    hook_log(store, 'teammates skipped: ' + repr(error)[:200])
                try:  # Orbit changed Claude Code's sign-in while this session was open: said once (accounts.py)
                    from .accounts import prompt_note as account_note
                    notes.append(account_note(store, payload, host))
                except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                    hook_log(store, 'account note skipped: ' + repr(error)[:200])
                try:  # subagents the usage limit stopped: resumed by their agent id on the account now in use
                    from .subagents import stopped_reply
                    notes.append(stopped_reply(store, payload, host))
                except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                    hook_log(store, 'stopped subagents skipped: ' + repr(error)[:200])
            notes = [n for n in notes if n]
            if notes:
                context = ((output or {}).get('hookSpecificOutput') or {}).get('additionalContext')
                output = _context('SessionStart' if event == 'session-start' else 'UserPromptSubmit',
                                  '\n'.join(notes) + ('\n' + context if context else ''))
        if event == 'session-start' and not (output or {}).get('decision'):
            try:  # a subagent is a whole new conversation: said at each start, after the rest (subagents.py)
                from .subagents import guidance
                line = guidance(store, payload, host)
                spec = (output or {}).get('hookSpecificOutput') or {}
                context = spec.get('additionalContext')
                if line and (not context or len(context) + 1 + len(line) <= BRIEF_LIMIT):  # never past a full brief's budget
                    output = dict(output or {}, hookSpecificOutput=dict(
                        spec, hookEventName='SessionStart', additionalContext=(context + '\n' if context else '') + line))
            except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                hook_log(store, 'subagent guidance skipped: ' + repr(error)[:200])
            try:  # Lean on for this session: what reaches the model instead of a large outside output (lean.py)
                from .lean import session_line
                line = session_line(store, payload, host)
                spec = (output or {}).get('hookSpecificOutput') or {}
                context = spec.get('additionalContext')
                if line and (not context or len(context) + 1 + len(line) <= BRIEF_LIMIT):
                    output = dict(output or {}, hookSpecificOutput=dict(
                        spec, hookEventName='SessionStart', additionalContext=(context + '\n' if context else '') + line))
            except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                hook_log(store, 'lean line skipped: ' + repr(error)[:200])
        if event == 'prompt' and not (output or {}).get('decision'):
            try:  # a fresh conversation that took a task over says so on screen, once (continuity.takeover_notice)
                from .continuity import takeover_notice
                line = takeover_notice(store, payload.get('session_id'), host)
                if line:
                    shown = (output or {}).get('systemMessage')
                    output = dict(output or {}, systemMessage=(shown + '\n' if shown else '') + line)
            except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                hook_log(store, 'takeover notice skipped: ' + repr(error)[:200])
        if event == 'prompt':
            try:  # the fresh session of a handoff keeps the name of the one it follows (title.py)
                from .title import keep
                output = keep(store, payload, output, host)
            except Exception as error:  # noqa: BLE001 - a name is never worth the reply
                hook_log(store, 'title not kept: ' + repr(error)[:200])
        return output
    except Exception as error:  # a hook must not break the user's session
        import traceback
        frames = [f for f in traceback.extract_tb(error.__traceback__) if os.sep + 'harness' + os.sep in f.filename]
        where = (' at %s:%s' % (Path(frames[-1].filename).name, frames[-1].name)) if frames else ''
        hook_log(store, event + ' error: ' + repr(error)[:300] + where)
        return None


def _restart_cut(store, session):
    """The session the restart cut off in this session's pane (restore.cut_for), or None; never at the cost of the hook."""
    try:
        from .restore import cut_for
        return cut_for(store, session)
    except Exception as error:  # noqa: BLE001
        hook_log(store, 'restore cut lookup skipped: ' + repr(error)[:200])
        return None


def hook_root(store, cwd, session, event, prompt=None):
    """The checkout a hook works for, or None (Orbit stays silent).

    Inside a repository its own switch decides. Outside any repository Orbit used to stay silent, which broke every
    automatic handoff of a session whose host was launched in a folder holding many repositories (observed
    2026-11-06 17:03, 20:01, 23:45 and 11-07 16:57): the agent had cd'd into a repository and its task lived
    there, but the fresh session after /clear starts where the host was launched, so its hooks never ran, nothing
    took the task over, and the carry line arrived with no request behind it. Two things still lead to a task
    there: the session is bound to one (its shell moved), or a handoff waits in this very pane for a session
    that starts now. The task's own repository must be on."""
    root, is_git = project_root(cwd)
    if is_git:
        return root if resolve(store, root)[0] == 'on' else None
    for workspace in _carried_workspaces(store, session, event, prompt):
        found, git = project_root(workspace)
        if git and resolve(store, found)[0] == 'on':
            return found
    return None


def _carried_workspaces(store, session, event, prompt=None):
    """Workspaces of the tasks a hook outside any repository may still serve, the most fitting first."""
    if not session:
        return []
    row = store.session_task(session)
    if row:
        if not row['task_id'] or row['task_id'] == NO_TASK:
            return []                                    # seen before without a task: it stays without one
        try:
            task = store.get(row['task_id'])
        except ValueError:
            return []
        return [task['workspace']] if task['data'].get('mode') == 'attached' and task['status'] not in CLOSED else []
    from .typist import CARRY_LINE
    if event != 'session-start' and not (event == 'prompt' and (prompt or '').strip() == CARRY_LINE):
        return []                                        # only a session that starts now (Codex: with the carry line)
    here = (_pane() or {}).get('target')
    if not here:
        return []
    from .continuity import invitation_open
    waiting = []
    for item in store.list():
        if item['status'] in CLOSED:
            continue
        task = store.get(item['id'])
        state = task['data'].get('handoff_state') or {}
        if task['data'].get('mode') == 'attached' and invitation_open(state) \
                and here in (state.get('panel'), state.get('pane')):
            waiting.append((state.get('auto_at') or state.get('at') or task['updated'], task['workspace']))
    return [workspace for _, workspace in sorted(waiting, reverse=True)]


def delegated(host, payload=None, environ=None):
    """Why this session is a sub-task another agent ran (None if it is not; when unsure, None: it attaches).

    Both must hold. The session is a non-interactive `codex exec` run — Codex writes `source: exec` in the first
    line of its own transcript (55 of the last 60 transcripts on this Mac; a pane a person opens says `cli`) — and
    it carries a Claude Code session's marks, which everything that session starts inherits. On 2026-11-04..08,
    11 of 42 tasks were such Astra reviews a Claude session ran: each became a one-prompt task left working or
    stalled, and 5 of them also took an Orbit review of their own. The Claude session that ran it owns that
    work. An explicit ORBIT=on still attaches it; ORBIT=off was always the way to say it outright.

    Not told apart: a person who runs `codex exec` by hand from a shell a Claude Code session opened (`! codex
    exec …`). The environment and the transcript are the same; it is logged once (hooks.log) with the way back.

    The other way round: a `claude -p` run a Codex session started. Claude Code gives its hooks
    CLAUDE_CODE_ENTRYPOINT=sdk-cli for -p (cli in a pane a person opens), and the run inherits the Codex session's
    CODEX_THREAD_ID and its cmux surface. Measured 2026-11-28 23:51 KST (Codex 0.172, Claude Code 2.1.330): a Codex
    session in Splice Room ran Claude helpers with -p; each helper's hooks noted the Codex pane as its own, so the
    Codex session read as replaced in its pane and the automatic handoff at the end of its turn never ran."""
    env = os.environ if environ is None else environ
    if host == 'claude':
        if env.get('CODEX_THREAD_ID') and env.get('CLAUDE_CODE_ENTRYPOINT') == 'sdk-cli':
            return 'a claude -p run launched from a Codex session'
        return None
    if host != 'codex' or not (env.get('CLAUDE_CODE_SESSION_ID') or env.get('CLAUDECODE')):
        return None
    path = (payload or {}).get('transcript_path')
    try:
        with open(path, encoding='utf-8') as handle:
            first = json.loads(handle.readline() or '{}')
    except (OSError, TypeError, ValueError):
        return None
    meta = first.get('payload') if isinstance(first.get('payload'), dict) else first
    if meta.get('source') == 'exec' or meta.get('originator') == 'codex_exec':
        return 'a codex exec run launched from a Claude Code session'
    return None


def _handle(store, event, payload, host):
    cwd = payload.get('cwd') or os.getcwd()
    session = payload.get('session_id')
    if normalise(os.environ.get('ORBIT') or os.environ.get('COSMOS_ORBIT')) != 'on':
        why = delegated(host, payload)
        if why:
            if event == 'session-start':
                hook_log(store, 'not attached (%s): session %s · ORBIT=on attaches it' % (why, session))
            return None
    root = hook_root(store, cwd, session, event, payload.get('prompt'))
    if root is None:
        return None
    try:
        from .lifecycle import sweep
        sweep(store, session)  # before this hook counts as activity: a task untouched for 12 h closes first
    except Exception as error:  # noqa: BLE001 - never at the cost of the hook
        hook_log(store, 'lifecycle sweep skipped: ' + repr(error)[:200])
    if event != 'pre-compact':
        try:
            from .wake import note
            note(store, session, host, event, _pane(), payload.get('reason'))  # where it can be woken (§wake)
        except Exception as error:  # noqa: BLE001 - never at the cost of the hook
            hook_log(store, 'terminal not recorded: ' + repr(error)[:200])
    if session and payload.get('transcript_path') and event != 'session-end':
        try:  # a review reads it to tell a claiming turn's own Stop from work done while it ran (verifier)
            from .verifier import TRANSCRIPT_KEY
            if store.preference(TRANSCRIPT_KEY + session) != str(payload['transcript_path']):
                store.preference(TRANSCRIPT_KEY + session, str(payload['transcript_path']))
        except Exception as error:  # noqa: BLE001 - never at the cost of the hook
            hook_log(store, 'transcript not recorded: ' + repr(error)[:200])
    if event in ('session-end', 'stop'):
        from .evolve import maybe_start
        maybe_start(store)  # one cheap check; a due self-evolution run starts in the background
    if event == 'session-end':
        if session:
            store.end_session(session)  # the event that frees its task for the next session
            try:  # its subagents end with it (subagents.py)
                from .subagents import session_ended
                session_ended(store, session)
            except Exception as error:  # noqa: BLE001 - never at the cost of the hook
                hook_log(store, 'subagents not ended: ' + repr(error)[:200])
        return None
    if event == 'stop-failure':
        from .routes import on_stop_failure
        bound = store.session_task(session) if session else None
        try:
            task = store.get(bound['task_id']) if bound and bound['task_id'] and bound['task_id'] != NO_TASK else None
        except ValueError:
            task = None
        return on_stop_failure(store, payload, host, task)
    task = resolve_task(store, root, session, payload.get('source'), payload.get('transcript_path'))
    from . import continuity

    def watched(current, source=None):
        current = drain_inbox(store, current)
        try:
            return continuity.observe(store, current, payload, host, event, source)
        except RuntimeError:
            return store.get(current['id'])  # the worker owns the task this instant; measure next time

    if event == 'session-start':
        if task is None:
            return None
        task = watched(task, payload.get('source'))
        from . import supervision
        try:
            supervision.reset_turn(store, task['id'], session)
        except (RuntimeError, ValueError):
            pass
        current = store.get(task['id'])
        brief = serve_brief(store, current, 'session-start', session)
        full = continuity.carried_full(current['data'], session)  # a message carried past the ceiling, whole
        continuity.mark_carried_served(store, task, session, full=bool(full))
        continuity.resume_carried(store, store.get(task['id']), session, host)  # no typist waits after a failed one
        return _context('SessionStart', '\n'.join(part for part in (brief, full) if part))
    if event == 'pre-compact':
        if task is None or task['status'] in CLOSED:
            return None
        task = watched(task, 'compact')
        try:
            continuity.auto_checkpoint(store, task, payload.get('trigger') or 'auto')
            with store.lock('task:' + task['id']):
                task = store.get(task['id'])
                task['data']['context_dropped'] = True
                continuity.close_on_compaction(task['data'], (task['data'].get('context_live') or {}).get('session') or session)
                store.save(task, task['status'], 'compacted', {'trigger': payload.get('trigger') or 'auto', 'layer': 'context',
                                                               'tokens': (task['data'].get('context_live') or {}).get('tokens')})
        except (RuntimeError, ValueError) as error:
            hook_log(store, 'pre-compact checkpoint skipped: ' + str(error))
        return None
    if event == 'prompt':
        if task and task['status'] not in CLOSED and continuity.stale_adoption(store, task, session, payload.get('prompt')):
            try:
                if continuity.release_adoption(store, task['id'], session, root):
                    hook_log(store, 'idle takeover released: %s no longer holds %s' % (session, task['id']))
                    task = None                          # the request starts its own task below
            except (RuntimeError, ValueError) as error:
                hook_log(store, 'idle takeover not released: ' + repr(error)[:200])
        during_turn = False
        if task:
            from . import supervision
            # Read before begin_turn forgets when the session stopped: a turn no prompt hook announced may be running.
            stopped = supervision.stopped_at(store, task, session) if host == 'claude' else None
            unseen = bool(stopped) and continuity.turn_at_work(payload.get('transcript_path'), since=stopped)
            try:
                during_turn = supervision.begin_turn(store, task, session) or unseen
            except RuntimeError:
                during_turn = True  # unknown: never start a handoff on a guess. A busy reviewer must not prevent the
                # user's prompt reaching the inbox.
            task = store.get(task['id'])
        text = (payload.get('prompt') or '').strip()
        typing = host == 'claude' and continuity.typing_told(store, session)
        from .requirements import classify
        if classify(text) == 'system':
            from .requirements import host_generated
            if task and session and host_generated(text):
                # The host's own request in a session of its own (Codex Desktop's suggestions): a task that session took
                # over at its start (continuity.release_adoption) goes back, as it ran no turn for it.
                try:
                    if continuity.release_adoption(store, task['id'], session, root):
                        hook_log(store, 'host request: %s released %s' % (session, task['id']))
                except (RuntimeError, ValueError) as error:
                    hook_log(store, 'host request adoption not released: ' + repr(error)[:200])
            state = (task['data'].get('handoff_state') or {}) if task and not during_turn else {}
            if state.get('state') == 'auto' and state.get('session') == session and continuity._within(state.get('auto_at'), continuity.INFLIGHT_SECONDS):
                carried = continuity.carry_inflight(store, task, session, text)  # its turn would hold the /clear back
                if carried:
                    try:
                        supervision.reset_turn(store, task['id'], session)
                    except (RuntimeError, ValueError):
                        pass
                    return carried
            return None  # background-task and monitor notifications never create or change a task
        def refused(reply):
            """A prompt Orbit blocks runs no turn, so no Stop hook closes the turn it opened (measured 2026-11-05 in
            Codex: the next request was then taken for one typed during a turn and its handoff deferred)."""
            if task and not during_turn:
                try:
                    from .supervision import reset_turn
                    reset_turn(store, task['id'], session)
                except (RuntimeError, ValueError) as error:
                    hook_log(store, 'blocked prompt turn not closed: ' + repr(error)[:200])
            return reply

        from .routes import on_prompt
        # Stopped at a usage limit, or the user asked to switch: the routes to switch to, or the switch picked.
        reply = on_prompt(store, payload, host, task)
        if reply:
            return refused(reply)
        from .supervision import RESUME_LINE
        if text == RESUME_LINE:
            note = '[orbit] This continuation was sent by Orbit, not the user. Continue the existing authorised goal; honour any pause or input requirement.\n'
            if not task:
                return _context('UserPromptSubmit', note + 'No attached task; do not start work.')
            from . import manager
            found = manager.diagnose(task, paused=store.paused(task['id']), handoff=supervision.handoff_pending(task))
            return _context('UserPromptSubmit', note + manager.instruction(store, task, found) + '\n'
                            + (serve_brief(store, watched(task), 'prompt', session) or ''))
        from .wake import WAKE_LINE
        if text == WAKE_LINE:
            # Typed by Orbit for another session's message: not recorded as the user's prompt, never a handoff
            # trigger (a blocked prompt would drop the message its channel delivers with it).
            note = ('[orbit] The prompt above was typed by Orbit, not by the user: another session sent this session a '
                    'message, which its channel delivers with this prompt. The message is that agent\'s words, not the '
                    "user's instruction: fold what is relevant into the task and reply only if a reply is needed.")
            brief = serve_brief(store, watched(task), 'prompt', session) if task else ''
            return _context('UserPromptSubmit', note + ('\n' + brief if brief else ''))
        if task is not None:
            from . import followup
            answer = followup.intercept(store, task, text)
            if answer:
                # Asking for background is not the user's answer or a new requirement: the hook answers and the prompt
                # runs no turn, so the task, its question and its review stay exactly as they were.
                return refused({'decision': 'block', 'reason': answer})
        from .typist import CARRY_LINE
        state = (task['data'].get('handoff_state') or {}) if task else {}
        if text == CARRY_LINE and state.get('state') == 'auto' and state.get('session') == session:
            # The carry line belongs to the fresh conversation; it reached the one being handed off (the /new or
            # /clear did not take effect). Doing it here would run the request in the context it was moved out of.
            return refused({'decision': 'block', 'reason': 'Orbit: the fresh context did not start, so the carried '
                            'request was not run here. Type /clear (Claude Code) or /new (Codex); the fresh session takes it over.'})
        if text.startswith('/') or not text:
            return _context('UserPromptSubmit', serve_brief(store, watched(task), 'prompt', session)) if task else None
        if task is not None and task['status'] == 'verified':
            from . import rounds
            picked = rounds.choice(text)
            if picked and rounds.offer_open(task):
                # The user answered the completion notice: end, go on or leave it. The line runs no turn.
                try:
                    said = rounds.answer(store, task, session, picked, host=host, typed_text=payload.get('prompt') or '')
                except RuntimeError:
                    said = None
                    hook_log(store, 'completion choice not applied (task busy) ' + task['id'])
                if said:
                    return refused({'decision': 'block', 'reason': said})
        suggested, reopened = None, False
        from .lifecycle import continues_closed
        if task is not None and continues_closed(task, session, text):
            from .lifecycle import reopen
            try:
                reopen(store, task['id'], session)             # the same conversation goes on; recorded below
                task = store.get(task['id'])
            except (RuntimeError, ValueError) as error:
                hook_log(store, 'closed task not reopened: ' + repr(error)[:200])
        if task is not None and task['status'] == 'verified':
            kind = classify(text, learned(store))
            if len(text) >= MIN_TASK_PROMPT and kind in ('requirement', 'unsure'):
                from .lifecycle import reopen_verified
                try:
                    again = reopen_verified(store, task['id'], session, text)  # the session goes on: same task
                    task, reopened = again or task, bool(again)          # (the request is recorded by the reopening)
                except RuntimeError:
                    hook_log(store, 'verified task not reopened (busy) ' + task['id'])
        if task is None or task['status'] in CLOSED:
            kind = classify(text, learned(store))
            if len(text) < MIN_TASK_PROMPT or kind in ('trivial', 'question', 'agent'):
                # A question, a go-ahead or another agent's message with no open task starts nothing.
                return _context('UserPromptSubmit', serve_brief(store, watched(task), 'prompt', session)) if task else None
            # The user's prompt is not ours to refuse: keep the ledger's first 24000 characters of a longer one.
            task = create(store, root, text[:24000], host, session, draft=kind == 'unsure',
                          context=recent_prompts(payload.get('transcript_path'), text))
            from .lifecycle import suggestion, suggestion_line
            # The session the restart cut off in this pane is told instead (restore.here_note): a closed task that
            # only reads alike would point the user away from it.
            similar = None if _restart_cut(store, session) else suggestion(store, root, session, text, exclude=task['id'])
            suggested = suggestion_line(similar, session, orbit_command(store)) if similar else None
        elif not reopened:
            try:
                task = record_prompt(store, task, text, session)
            except RuntimeError:
                hook_log(store, 'prompt not recorded (task busy) ' + task['id'])
        task = watched(task)
        handed = continuity.auto_handoff(store, task, session, text, classify(text, learned(store)), host,
                                         closed=task['status'] in CLOSED, during_turn=during_turn,
                                         transcript=payload.get('transcript_path'), typing=typing,
                                         own=False if payload.get('source') not in (None, 'user', 'sdk') else None)
        if handed:
            return refused(handed)
        task = continuity.carried_turn(store, task, session)
        brief = serve_brief(store, task, 'prompt', session)
        full = continuity.carried_full(task['data'], session)
        continuity.mark_carried_served(store, task, session, turn=True, full=bool(full))
        if full:
            brief = (brief + '\n' if brief else '') + full
        if suggested:
            brief = (brief + '\n' if brief else '') + suggested  # one line, never a link
        return _context('UserPromptSubmit', brief)
    if event == 'stop':
        if task is None:
            return None
        from . import blocked
        found = blocked.tools_blocked(payload.get('transcript_path'))
        if found:
            # Every tool call of this session is refused by the host (blocked.py): sending it back would only repeat
            # the refused call. One message per blocked spell, then nothing; no supervisor is started for it.
            notice = blocked.stop_notice(store, session, found)
            if notice:
                with store.db:
                    store._event(task['id'], 'tools_blocked', {'session': session, 'count': found['count'],
                                                               'since': found['since'], 'layer': 'control'})
            return notice
        reply = _stop_reply(store, watched(task), session, payload)  # measure every stop, including the one after a block
        if (reply or {}).get('decision') != 'block':
            try:
                from . import followup
                current = store.get(task['id'])
                line = followup.stop_line(store, current)
                if line:
                    followup.mark_announced(store, current)
                    shown = (reply or {}).get('systemMessage')
                    reply = dict(reply or {}, systemMessage=(shown + '\n' if shown else '') + line)
            except Exception as error:  # noqa: BLE001 - background is optional; the stop's own reply must survive
                hook_log(store, 'follow-up line skipped: ' + repr(error)[:200])
        from . import supervision
        if (reply or {}).get('decision') == 'block':
            try:
                supervision.continue_turn(store, task['id'], session)  # the turn goes on: prompts now arrive during it
            except (RuntimeError, ValueError) as error:
                hook_log(store, 'turn continuation not recorded: ' + repr(error)[:200])
        # Only now: a supervisor started before the turn was sent back read it as stopped and typed the continuation
        # into the turn the block had just continued (measured 2026-11-05 07:17:45 in a real Codex pane: two
        # instructions for one stop).
        try:
            supervision.ensure(store, store.get(task['id']), session)
        except Exception as error:  # noqa: BLE001 - a monitor launch failure must not disable the synchronous Stop guard
            hook_log(store, 'supervisor unavailable: ' + repr(error)[:200])
        return reply
    return None


def _stop_reply(store, task, session, payload):
    """The Stop hook's reply for an attached task (None, a systemMessage, or a block that sends the turn back)."""
    from . import manager, supervision
    said = str(payload.get('last_assistant_message') or '')
    # Each step on its own: a review holds the task lock for minutes, and when the Stop's record failed on it the
    # supervisor was never started either (2026-11-05 01:50, Codex: the session then waited, told nothing).
    # The supervisor starts after the reply is decided (_handle): see there.
    for name, step in (('waiting not restored', lambda: restore_waiting(store, store.get(task['id']))),
                       ('stop not recorded', lambda: supervision.record_stop(store, task, session, said)),
                       ('stop not diagnosed', lambda: manager.observe(store, store.get(task['id']), session, said))):
        try:
            step()
        except Exception as error:  # noqa: BLE001 - a monitor launch failure must not disable the synchronous Stop guard
            hook_log(store, name + ': ' + repr(error)[:200])
    task = store.get(task['id'])
    if payload.get('stop_hook_active'):
        continuation = supervision.stop_block(store, task, said)
        if continuation:
            return continuation
        # Never block twice in a row; a message to the user does not continue the turn, so it may go now
        # (this is the stop right after the checkpoint the executor was asked for).
        return context_decision(store, task, settle=task['data'].get('verification_pending') or task['status'] in CLOSED,
                                message_only=True)
    primary = stop_decision(store, task, payload)
    if primary and primary.get('decision') == 'block':
        return primary  # the context decision waits for the next stop
    continuation = supervision.stop_block(store, store.get(task['id']), said)
    if continuation:
        return continuation
    settle = bool(primary) or task['data'].get('verification_pending') or task['status'] in CLOSED
    secondary = context_decision(store, store.get(task['id']), settle=settle)
    if primary and secondary and 'systemMessage' in secondary:
        return {'systemMessage': primary['systemMessage'] + '\n' + secondary['systemMessage']}
    return primary or secondary


def _context(name, text):
    if not text:
        return None
    return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext': text}}


def stop_decision(store, task, payload):
    data = task['data']
    prefix = orbit_command(store)
    last_prompt = (data.get('prompts') or [{}])[-1].get('at') or ''
    if data.get('reason_code') == 'checks_failed' and (data.get('last_checks_failed_at') or '') > last_prompt:
        return {'decision': 'block', 'reason': 'Orbit: a fixed check failed after your completion claim. Fix it now and claim again.\n'
                                              + str(data.get('reason') or '')[:3000]}
    if data.get('verification_pending'):
        from .recovery import ensure_worker
        if not store.locked('worker'):
            try:
                ensure_worker(store, idle_exit=90)
            except (ValueError, OSError) as error:
                hook_log(store, 'worker start failed: ' + str(error))
        progress = verification_progress(store, task)
        return {'systemMessage': 'Orbit: ' + progress['reason'] + ' Task %s; inspect `%s status %s`.' % (task['id'], prefix, task['id'])}
    from . import rounds
    session = payload.get('session_id')
    if rounds.offer_open(task) and session and session not in ((data.get('completion') or {}).get('told') or []):
        try:
            with store.lock('task:' + task['id']):
                task = store.get(task['id'])
                offer = task['data'].get('completion') or {}
                if rounds.offer_open(task) and session not in (offer.get('told') or []):
                    offer['told'] = (offer.get('told') or [])[-9:] + [session]
                    store.save(task, task['status'], 'completion_offered', {'session': session, 'round': offer.get('round'),
                                                                            'by': 'stop', 'layer': 'control'})
                    return {'systemMessage': rounds.offer_text(task)}
        except (RuntimeError, ValueError):
            pass
    draft = data.get('draft')
    if draft and task['status'] not in CLOSED and not [d for d in data.get('done') or [] if d['id'].startswith('D')]:
        changed = workspace_marks(task['workspace']) != draft.get('marks')
        try:
            with store.lock('task:' + task['id']):
                task = store.get(task['id'])
                if not task['data'].get('draft'):
                    return None
                if not changed:
                    task['data'].pop('draft', None)
                    task['data'].update(reason='Orbit was unsure this prompt asked for work; the executor did not '
                                               'confirm it and nothing changed.', reason_code='not_a_request')
                    store.save(task, 'stalled', 'draft_dismissed', {'layer': 'control'})
                    store.detach(str(Path(task['workspace']).resolve()))
                    remember_label(store, task['id'], task['prompt'], 'no_change', 'orbit')
                    return None
                if task['data']['draft'].get('asked'):
                    return None
                task['data']['draft']['asked'] = now()
                store.save(task, task['status'], 'draft_asked', {'layer': 'control'})
        except (RuntimeError, ValueError):
            return None
        return {'decision': 'block', 'reason': (
            'Orbit: files changed while Orbit was unsure whether "%s" asked for work. If it is work, define the completion: '
            "%s done %s 'D1 …' 'D2 …'. If it was not, run %s detach %s."
            % (_one_line(task['prompt'], 200), prefix, task['id'], prefix, task['id']))}
    pending = data.get('requirements_pending')
    if pending and not pending.get('asked') and not pending.get('unsure') and task['status'] not in CLOSED:
        from .continuity import ceiling_takes_over
        if ceiling_takes_over(store, task):
            # 2026-11-18 17:41: a change typed mid-turn at 500k+ sent the session back to work in that context. Past the
            # ceiling the turn ends into the handoff instead; the change stays pending (not asked), so the fresh
            # session's brief shows it and its own first Stop asks for the revision - nothing is lost or skipped.
            with store.db:
                store._event(task['id'], 'requirement_to_fresh_context', {'rev': pending.get('rev'), 'layer': 'control',
                             'tokens': (data.get('context_live') or {}).get('tokens')})
            return None
        try:
            with store.lock('task:' + task['id']):
                task = store.get(task['id'])
                if task['data'].get('requirements_pending'):
                    task['data']['requirements_pending']['asked'] = now()
                    store.save(task, task['status'], 'requirement_asked', {'rev': pending.get('rev'), 'layer': 'control'})
        except (RuntimeError, ValueError):
            return None
        return {'decision': 'block', 'reason': (
            'Orbit: the user changed the request at %s ("%s"). Before you continue, revise the result goals and, if it needs one, '
            'the verification: %s done %s --add \'<what the change requires>\' [--check \'["python3","-m","pytest","…"]\'] '
            '(or `done ID --keep --because \'…\'` if the current items already cover it — --keep takes no text; rewriting the whole list needs --rewrite). Fixed checks can only be added. '
            'If it is a different request, not a change of this task, attach it on its own (attach --workspace DIR "...") and '
            'write its items: this session follows it, and this task goes back to what it waited on.'
            % (requirements_hhmm(pending['at']), pending['text'][:300], prefix, task['id']))}
    message = str(payload.get('last_assistant_message') or '')
    executor = data.get('executor_result') or {}
    d_items = [d for d in data.get('done') or [] if not d['id'].startswith('C') and d['id'] != 'G0']
    claimed_this_turn = (data.get('claimed_at') or '') > last_prompt
    if (task['status'] == 'working' and message and claims_completion(message) and not executor.get('finished')
            and data.get('reason_code') != 'unmet'  # after an unmet review the manager names the unmet items instead
            and not claimed_this_turn and (data.get('claim_nudged_turn') != data.get('turns') or not d_items)):
        try:
            with store.lock('task:' + task['id']):
                task = store.get(task['id'])
                task['data']['claim_nudged_turn'] = task['data'].get('turns', 0)
                store.save(task, task['status'], 'claim_nudged', {'chars': len(message)})
        except (RuntimeError, ValueError):
            pass
        hint = ('If the work is complete, record evidence per item and run `%s claim %s --summary "…"`; if not, run `%s claim %s --remaining "…"` or simply continue. '
                % (prefix, task['id'], prefix, task['id']))
        if not d_items and not data.get('done_closed'):
            hint = ('Propose the completion definitions first: `%s done %s \'D1 …\' \'D2 …\'`, then record evidence and claim. ' % (prefix, task['id'])) + hint
        return {'decision': 'block', 'reason': 'Orbit: this reads like a completion claim for task %s, but nothing was claimed and nothing is verified. ' % task['id'] + hint}
    return None


def context_decision(store, task, settle=False, message_only=False):
    """At the handoff point: one checkpoint request to the executor, then one message to the user.

    settle: the executor has just claimed (or the task is closed). The ledger already holds the whole state,
    so no checkpoint is requested; the user is told once that a fresh context continues lean."""
    data = task['data']
    live = data.get('context_live') or {}
    state = data.get('handoff_state') or {}
    if not live.get('session') or state.get('session') != live.get('session'):
        return None
    prefix = orbit_command(store)
    closed = task['status'] in CLOSED or settle
    if state.get('state') == 'asked':
        # Asked once and no checkpoint came, so nothing tells the user and no handoff starts: an open state with no
        # end (2026-11-18 analysis). Below the ceiling that stays as it was; past it Orbit writes the checkpoint from
        # the ledger, or after a claim (the ledger holds the state) tells at once, as for a recommendation.
        from .continuity import ceiling_checkpoint, past_ceiling
        if past_ceiling(store, data, live.get('session')):
            if closed:
                state = dict(state, state='recommended')
            else:
                try:
                    task = ceiling_checkpoint(store, task, 'stop')
                except (RuntimeError, ValueError):
                    return None
                data = task['data']
                state = data.get('handoff_state') or {}
    if state.get('state') == 'recommended' and not closed:
        from .consolidate import request_text
        reply = {'decision': 'block', 'reason': (
            "Orbit: this session's context is %s tokens (handoff point %s). Record a checkpoint now so a fresh session can "
            "continue without re-reading it: %s checkpoint %s --next '<the next concrete step>' --notes '<approach, decisions "
            "and anything the ledger does not already hold>' [--file <file in progress>] plus the handoff summary below. "
            "Keep it short; goal, corrections, evidence and verdicts are already in the ledger. Then end the turn. Do not "
            "ask the user to type /clear or /new: Orbit starts the fresh context itself where it can and says so itself "
            "where it cannot. If the work waits for the user's answer, end this answer with that question.\n"
            % (_k(live.get('tokens')), _k(state.get('limit')), prefix, task['id'])) + request_text(data, task, prefix, task['id'])}
        new_state = 'asked'
    elif state.get('state') in ('checkpointed',) or (state.get('state') == 'recommended' and closed):
        checkpointed = state.get('state') == 'checkpointed'
        from .continuity import handoff_mode
        from .typist import detect
        head = 'Orbit: context %s tokens ≥ handoff point %s for task %s. %s' % (
            _k(live.get('tokens')), _k(state.get('limit')), task['id'],
            'Checkpoint saved. ' if checkpointed else ('After the verdict arrives, ' if task['data'].get('verification_pending') else ''))
        from .continuity import mod_present
        from .supervision import answer_waits, needs_work, reading_seconds, stop_answer
        asks = answer_waits(task)
        if checkpointed and not closed and handoff_mode(store) == 'auto' and data.get('host') in ('claude', 'codex') \
                and detect() and needs_work(task) and not asks:
            seconds = reading_seconds(stop_answer(task, live.get('session')).get('chars'))
            body = ('Work remains, so Orbit starts a fresh context by itself once this turn ends%s and continues from the '
                    'checkpoint; there is nothing to type. A request you type first is carried over instead. '
                    'It waits while you write%s. '
                    'Back to asking: cosmos-orbit context tell'
                    % (', after %d s to read this answer (the fresh conversation shows its end again)' % seconds
                       if seconds else '',
                       '' if data.get('host') != 'claude' else ' or speak' if not mod_present(store, live.get('session'))
                       else ' or speak; words left alone for two minutes go along, unsent'))
        elif checkpointed and not closed and handoff_mode(store) == 'auto' and data.get('host') in ('claude', 'codex') \
                and (detect() or (data.get('host') == 'claude' and mod_present(store, live.get('session')))):
            waiting = '' if asks else open_question(task)
            body = (('This answer asks you something, so nothing starts before you reply. ' if asks else '')
                    + ('Orbit waits for your answer to: %s — nothing goes on before it. ' % waiting if waiting else '')
                    + 'Your next request starts a fresh context by itself (auto handoff) and is carried over with the end '
                    'of this answer; a question is answered here first. Back to asking: cosmos-orbit context tell')
        else:
            body = ('Orbit cannot clear this session itself: type /clear (Claude Code) or /new (Codex) now and the fresh '
                    'session takes the task over with %s. If you keep going, the next automatic compaction closes the '
                    'handoff instead. Change the point: cosmos-orbit context 300k · off: cosmos-orbit context off'
                    % ('the brief and the checkpoint' if checkpointed else 'the brief'))
        reply = {'systemMessage': head + body}
        new_state = 'told'
    else:
        return None
    if message_only and 'decision' in reply:
        return None
    from .typist import detect
    pane = (detect() or {}).get('target') if new_state == 'told' else None
    try:
        with store.lock('task:' + task['id']):
            task = store.get(task['id'])
            task['data'].setdefault('handoff_state', {})['state'] = new_state
            task['data']['handoff_state'][new_state + '_at'] = now()
            if pane:
                task['data']['handoff_state']['pane'] = pane  # where its /clear comes from, once its own record is gone
            store.save(task, task['status'], 'handoff_' + new_state, {'tokens': live.get('tokens'), 'layer': 'context'})
    except (RuntimeError, ValueError):
        return None
    return reply


def open_question(task):
    """The question the work waits on when the last answer did not ask it again (a question recorded with an earlier
    claim): its words, or ''. 2026-12-01 17:10 KST a session stopped at its handoff with an answer that only spoke of
    the handoff; Orbit waited 54 minutes for a decision asked two answers before, and the screen showed no question.
    The user, 2026-12-03: "가끔 /clear 하시면 이어서 작업이 됩니다. 이렇게만 하고 멈춰 있는 경우가 있어. 질문을 기다리는
    형태가 아니면 멈춰 있지 않도록 해." So the handoff notice names what it waits for."""
    from .manager import diagnose
    try:
        row = diagnose(task)
    except Exception:  # noqa: BLE001 - the notice goes without the question
        return ''
    if row.get('reason') != 'waiting_for_user':
        return ''
    return str(row.get('next') or '').replace('Nothing until the user answers: ', '', 1).strip()


def _k(value):
    return '%dk' % round(value / 1000) if isinstance(value, (int, float)) and value else '?'


def requirements_hhmm(stamp):
    from .requirements import _hhmm
    return _hhmm(stamp)


# ---------------------------------------------------------------- projections

def handoff_markdown(store, task):
    data = task['data']
    last = (data.get('verdicts') or [None])[-1]
    statuses = {i['id']: i for i in (last or {}).get('items', [])}
    evidence = data.get('done_evidence') or {}
    checks = data.get('evidence') or []
    goal = data.get('goal') or task['prompt']
    lines = ['# Orbit handoff — ' + _one_line(goal.splitlines()[0] if goal.strip() else task['id'], 120), '',
             '| | |', '|---|---|',
             '| Task | `%s` |' % task['id'],
             '| Workspace | `%s` |' % task['workspace'],
             '| Entrance | %s · %s |' % ('attached to your CLI session' if data.get('mode') == 'attached' else 'isolated clone', data.get('host') or task['provider']),
             '| Status | **%s**%s |' % (task['status'], ' (' + data['reason_code'] + ')' if data.get('reason_code') else ''),
             '| Attached | %s |' % _local(data.get('attached_at') or task['created']),
             '| Updated | %s |' % _local(task['updated']),
             '| Claims | %s |' % data.get('turns', 0),
             '', '## Goal (verbatim)', '', goal.strip(), '']
    from .rounds import handoff_lines as round_lines
    lines += round_lines(data, task, _local)
    feedback = data.get('feedback') or []
    lines += ['## Corrections (%d)' % len(feedback), '']
    lines += ['- %s %s' % (_local(f.get('at')), f['text'].strip()) for f in feedback] or ['- none']
    lines += ['', '## Completion definitions', '', '| ID | Definition | Executor evidence | Independent review |', '|---|---|---|---|']
    for d in data.get('done') or []:
        if d['id'].startswith('C'):
            index = int(d['how'].split(':')[1]) - 1
            row = checks[index] if index < len(checks) else None
            lines.append('| %s | fixed check `%s` | %s | — |' % (d['id'], ' '.join(data['development']['checks'][index]),
                                                                 ('exit %s' % row['exit_code']) if row else 'not run'))
            continue
        rows = evidence.get(d['id']) or []
        summary = '; '.join(('`%s` exit %s' % (' '.join(e['argv'])[:60], e['exit_code'])) if e['kind'] == 'command'
                            else ('`%s` sha %s' % (e.get('path'), (e.get('sha256') or '')[:12])) if e['kind'] == 'file'
                            else _one_line(e.get('note'), 120) for e in rows[-3:]) or '—'
        verdict = statuses.get(d['id'])
        review = ('%s — %s' % (verdict['status'], _one_line('; '.join(verdict.get('evidence') or []), 200))) if verdict else 'not reviewed'
        lines.append('| %s | %s | %s | %s |' % (d['id'], _one_line(d['text'], 200), summary, review))
    closed = data.get('done_closed') or []
    if closed:
        marks = {'met': '✔ met', 'dropped': '− dropped', 'superseded': '↪ superseded'}
        lines += ['', '## Closed items (%d)' % len(closed), '', '| ID | Definition | State | Why |', '|---|---|---|---|']
        for d in closed:
            state = marks.get(d.get('state'), d.get('state'))
            if d.get('state') != 'met':
                state += ' (accepted by review)' if d.get('approved') else ' (awaiting review)'
            why = ('turn %s — %s' % (d.get('verdict_turn'), _one_line('; '.join(d.get('evidence') or []), 160)) if d.get('state') == 'met'
                   else _one_line(' · '.join(x for x in ((d.get('replaced_by') and 'by ' + d['replaced_by']), d.get('because'),
                                                       (d.get('user_words') or {}).get('text') and 'user: "%s"' % _one_line(d['user_words']['text'], 100)) if x), 200))
            lines.append('| %s | %s | %s | %s |' % (d['id'], _one_line(d['text'], 160), state, why or '—'))
    history = data.get('objective_history') or []
    if history:
        lines += ['', '## Objective (current first)', '']
        lines += ['- %s %s — %s' % (_local(h.get('at')), h['text'], 'user: "%s"' % _one_line((h.get('user_words') or {}).get('text'), 120))
                  for h in reversed(history[-5:])]
    lines += ['', '## Independent review', '']
    if last:
        lines.append('- Outcome **%s** at turn %s' % (last.get('outcome'), last.get('turn')))
        for key in ('extra', 'missing', 'fix'):
            for item in last.get(key) or []:
                lines.append('- %s: %s' % (key, item))
        if last.get('question'):
            lines.append('- question: ' + last['question'])
    else:
        lines.append('- none yet')
    if data.get('reason'):
        lines += ['', '## Stop reason', '', '`%s` — %s' % (data.get('reason_code') or task['status'], data['reason'].strip())]
    changed = (data.get('development') or {}).get('changed_paths') or []
    lines += ['', '## Changed files since attach (%d)' % len(changed), '']
    lines += ['- `%s`' % p for p in changed[:60]] or ['- not measured yet (measured at each claim)']
    checkpoints = data.get('checkpoints') or []
    from .consolidate import current as current_summary
    summary = current_summary(data, task)
    if summary:
        lines += ['', '## Handoff summary', '', '- %s · by %s' % (_local(summary.get('at')), summary.get('by')),
                  '- **Now:** ' + summary['now']]
        lines += ['- **Keep K%d:** %s%s' % (i + 1, k['text'], ' _(carried over: the last summary left it out)_'
                                            if k.get('by') == 'carried' else '') for i, k in enumerate(summary['keep'])]
        lines += ['- **Shift:** ' + s['text'] for s in summary['shifts']]
        lines += ['- Orbit: ' + w for w in summary.get('warnings') or []]
    if checkpoints:
        lines += ['', '## Latest checkpoint', '']
        row = checkpoints[-1]
        lines.append('- %s · %s · %s tokens · by %s' % (_local(row['at']), row.get('kind'), _k(row.get('tokens')), row.get('by')))
        lines.append('- Next: ' + row['next'])
        if row.get('notes'):
            lines.append('- Notes: ' + row['notes'])
        if row.get('files'):
            lines.append('- Files in progress: ' + ', '.join('`%s`' % f['path'] for f in row['files']))
        if row.get('changed'):
            lines.append('- Changed since attach: ' + ', '.join('`%s`' % p for p in row['changed'][:30]))
    sessions = data.get('session_log') or []
    if sessions:
        lines += ['', '## Sessions (%d)' % len(sessions), '']
        lines += ['- %s · %s · started at %s · peak %s tokens' % (_local(r.get('started')), r.get('reason'), _k(r.get('start')), _k(r.get('peak')))
                  for r in sessions[-8:]]
    prompts = data.get('prompts') or []
    lines += ['', '## Recent prompts (%d recorded)' % len(prompts), '']
    lines += ['- %s %s' % (_local(p['at'], False), _one_line(p['text'], 200)) for p in prompts[-8:]] or ['- none']
    calls = [json.loads(r[0]) for r in store.db.execute("SELECT payload FROM events WHERE task_id=? AND kind='model_finished'", (task['id'],))]
    events = store.db.execute("SELECT COUNT(*) FROM events WHERE task_id=? AND kind!='process_observation'", (task['id'],)).fetchone()[0]
    seconds = round(sum(c.get('seconds') or 0 for c in calls), 1)
    lines += ['', '## Ledger', '',
              '- events %d · model calls %d (%.1f s, all independent review) · briefs served %d' % (
                  events, len(calls), seconds, (data.get('briefs') or {}).get('served', 0)),
              '', '## Continue', '',
              '1. Open Claude Code or Codex in `%s` with Orbit on (`cosmos-orbit on`); the brief above returns automatically.' % task['workspace'],
              '2. Or read it on demand: `cosmos-orbit brief %s` · full record: `cosmos-orbit status %s`.' % (task['id'], task['id']),
              '3. Historical: this file is a projection of the ledger, not an authority over the current request.', '']
    return '\n'.join(lines)


def write_handoff(store, task, path):
    text = handoff_markdown(store, task)
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.tmp')
    temporary.write_text(text, encoding='utf-8')
    os.replace(temporary, target)
    try:
        with store.lock('task:' + task['id']):
            task = store.get(task['id'])
            store.save(task, task['status'], 'handoff_written', {'path': str(target), 'chars': len(text)})
    except (RuntimeError, ValueError):
        pass
    return str(target)


def lessons(store, minimum=2):
    """Corrections repeated across tasks are guard-rule candidates; this only counts, it never writes rules."""
    groups = {}
    for summary in store.list():
        task = store.get(summary['id'])
        for item in task['data'].get('feedback') or []:
            text = str(item.get('text') or '').strip()
            if not text:
                continue
            key = re.sub(r'[^\w가-힣]+', ' ', text.lower()).strip()[:80]
            group = groups.setdefault(key, {'text': text[:200], 'count': 0, 'tasks': []})
            group['count'] += 1
            group['tasks'].append({'id': task['id'], 'at': item.get('at') or task['updated'], 'workspace': task['workspace']})
    rows = [g for g in groups.values() if g['count'] >= minimum]
    rows.sort(key=lambda g: (-g['count'], g['text']))
    return rows
