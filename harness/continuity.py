"""Context measurement and mid-task handoff, for attached sessions and unattended work.

A long session re-reads its whole context on every turn. Measured on 99 real Claude Code sessions over
14 days, the median session started at 78k tokens and peaked at 506k. Replaying those sessions with a
fresh-context handoff at 200k saved 31-51% of cost-equivalent tokens (input x1, cache write x1.25, cache
read x0.1) across re-read assumptions of 15k-80k tokens per handoff; 150k thrashed when re-reading was
heavy. The built-in default is 350k: replayed again on 113 sessions (2026-11-04) it still saved 32-38% while
handing off 3-6x less often than 200k (150-177 handoffs instead of 444-1,075), so a session is interrupted far
less for a few points of saving. scripts/measure_context_growth.py repeats the comparison locally.

The point is a setting, not a constant: `<home>/settings.json` holds it (section "handoff"), the
`cosmos-orbit context` command writes it, a hand edit takes effect at the next hook event, and
ORBIT_HANDOFF_AT overrides it for one terminal. Each host has its own point (section "hosts": Claude Code 300k,
Codex 250k built in), because the hosts' windows differ: Codex reports a 258,400-token window and compacts by
itself at 235-246k (50 compactions measured 2026-10-27..11-06), so its point is further capped to 80% of the window.
Claude Code reports no window but compacts by itself at 357-375k (13 compactions past 350k, 2026-11-10..14), so its
point is capped at 300k (CLAUDE_POINT_CAP): at 350k it compacted 13 times in those days, Orbit handed off 5.

Nothing here calls a model. A handoff is rebuilt from the ledger plus one short checkpoint the executor
writes about what the ledger cannot know: the approach in progress and the next concrete step.

A hook cannot clear its own session. So a handoff ends in one of three ways: the user types /clear (or /new),
the host compacts the session itself, or - with `cosmos-orbit context auto` in cmux or tmux - Orbit types it
(see typist.py). A compaction closes the open handoff and measures again from the compacted size, and an
open handoff expires: an invitation nobody took must never hand a task to an unrelated session later.
"""
import json
import os
from pathlib import Path
import re
import subprocess

from .store import now

DEFAULT_HANDOFF_AT = 350_000
HOSTS = ('claude', 'codex')
HOST_DEFAULTS = {'claude': 300_000, 'codex': 250_000}  # built-in point per host; a host's window still caps it (host_cap)
MIN_GROWTH = 60_000          # never hand off a session that has not grown this much since it started
SETTINGS_FILE = 'settings.json'
LEGACY_GLOBAL_KEY = 'handoff_at'        # before the settings file these lived in the ledger's preferences table
LEGACY_PROJECT_PREFIX = 'handoff_at:'
LEGACY_MODE_KEY = 'handoff_mode'
TAIL_BYTES = 4_000_000
RECORD_STEP = 10_000          # store a measurement when it moved this much (keeps the ledger readable)
INVITE_TTL_SECONDS = 12 * 3600  # an open handoff nobody took expires (observed: taken 18 hours later by unrelated work)
OPEN_STATES = ('recommended', 'asked', 'checkpointed', 'told', 'auto', 'auto_failed')
INVITING_STATES = ('checkpointed', 'told', 'auto', 'auto_failed')
MODES = ('tell', 'auto')      # 'auto' (default): Orbit types /clear where a typist or the mod exists, and asks the user
#                               only where neither does · 'tell': always ask the user to type /clear


# ---------------------------------------------------------------- settings

def parse_tokens(value, strict=True):
    """'200000', '200k', '1.5m', 'on' (default) or 'off' (0)."""
    text = str(value).strip().lower().replace(',', '').replace('_', '')
    if text in ('off', 'no', 'false', '0'):
        return 0
    if text in ('on', 'yes', 'true', 'default'):
        return DEFAULT_HANDOFF_AT
    match = re.fullmatch(r'(\d+(?:\.\d+)?)\s*([km]?)', text)
    if not match:
        raise ValueError('Give a token count such as 200000, 200k or 1.5m, or on / off')
    tokens = int(float(match[1]) * {'': 1, 'k': 1000, 'm': 1_000_000}[match[2]])
    if strict and 0 < tokens < 20_000:
        raise ValueError('A handoff point below 20k tokens would hand off on almost every turn')
    return tokens


def settings_path(store):
    return Path(store.home) / SETTINGS_FILE


def _migrate_legacy(store, path):
    """Move handoff settings from the ledger's preferences table into the file, once, so one place holds them."""
    if path.exists():
        return
    rows = [row for row in store.db.execute("SELECT key, value FROM preferences WHERE key LIKE 'handoff%'")
            if row[0] in (LEGACY_GLOBAL_KEY, LEGACY_MODE_KEY) or row[0].startswith(LEGACY_PROJECT_PREFIX)]
    if not rows:
        return
    section = {}
    for key, value in rows:
        if key == LEGACY_MODE_KEY:
            if value in MODES:
                section['mode'] = value
        elif key == LEGACY_GLOBAL_KEY:
            section['at'] = int(value)
        else:
            section.setdefault('projects', {})[key[len(LEGACY_PROJECT_PREFIX):]] = int(value)
    _write_file(path, {'handoff': section})
    with store.db:
        store.db.executemany('DELETE FROM preferences WHERE key=?', [(row[0],) for row in rows])


def _write_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('%s.%d.tmp' % (path.name, os.getpid()))
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def read_settings(store):
    """(the whole settings file, problem or None). A missing file is empty; a broken one never raises in a hook."""
    path = settings_path(store)
    _migrate_legacy(store, path)
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        return {}, 'cannot read %s: %s' % (path, exc)
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        return {}, '%s is not valid JSON (%s)' % (path, exc)
    if not isinstance(data, dict):
        return {}, '%s must hold a JSON object' % path
    return data, None


def _section(data):
    section = data.get('handoff')
    return section if isinstance(section, dict) else {}


def _projects(section):
    projects = section.get('projects')
    return projects if isinstance(projects, dict) else {}


def _tokens(value):
    """A value from the file: a number, '350k', 'on' or 'off'; None when absent or unreadable."""
    if value is None or isinstance(value, (list, dict)):
        return None
    try:
        return parse_tokens(value)
    except ValueError:
        return None


def update_settings(store, change, name='handoff'):
    """Read, change and write one section of the file under a lock ("handoff", or "offload" for offload.py). A file
    that cannot be parsed is the user's to fix: never overwrite it."""
    with store.lock('settings-file', timeout=2.0):
        data, problem = read_settings(store)
        if problem:
            raise ValueError(problem + ' - fix or remove it, then run the command again')
        section = data.get(name)
        if not isinstance(section, dict):
            section = data[name] = {}
        change(section)
        _write_file(settings_path(store), data)
    return data


def _hosts(section):
    hosts = section.get('hosts')
    return hosts if isinstance(hosts, dict) else {}


def host_default(host):
    return HOST_DEFAULTS.get(host, DEFAULT_HANDOFF_AT)


def resolve_threshold(store, root, host=None):
    """Winner first: ORBIT_HANDOFF_AT environment → project → this host's point → the default for every host →
    the host's built-in point. 0 means off."""
    env = os.environ.get('ORBIT_HANDOFF_AT')
    if env:
        try:
            return parse_tokens(env, strict=False), 'environment'
        except ValueError:
            pass
    section = _section(read_settings(store)[0])
    value = _tokens(_projects(section).get(str(Path(root).resolve())))
    if value is not None:
        return value, 'project'
    value = _tokens(_hosts(section).get(host)) if host else None
    if value is not None:
        return value, 'host'
    value = _tokens(section.get('at'))
    if value is not None:
        return value, 'default'
    return host_default(host), 'built-in'


def set_threshold(store, value, root=None, global_default=False, host=None):
    tokens = parse_tokens(value)
    if host:
        if host not in HOSTS:
            raise ValueError('The host is claude or codex')

        def change_host(section):
            hosts = section.get('hosts')
            if not isinstance(hosts, dict):
                hosts = section['hosts'] = {}
            hosts[host] = tokens
        update_settings(store, change_host)
        return {'scope': 'host', 'host': host, 'handoff_at': tokens, 'settings_file': str(settings_path(store))}
    if global_default:
        update_settings(store, lambda section: section.__setitem__('at', tokens))
        return {'scope': 'default', 'handoff_at': tokens, 'settings_file': str(settings_path(store))}
    project = str(Path(root).resolve())

    def change(section):
        projects = section.get('projects')
        if not isinstance(projects, dict):
            projects = section['projects'] = {}
        projects[project] = tokens
    update_settings(store, change)
    return {'scope': 'project', 'root': project, 'handoff_at': tokens, 'settings_file': str(settings_path(store))}


def clear_threshold(store, root=None, global_default=False, host=None):
    """Remove a stored point so the next scope applies again (`cosmos-orbit context reset [--global | --host H]`)."""
    project = str(Path(root).resolve()) if root is not None else None

    def change(section):
        if host:
            _hosts(section).pop(host, None)
        elif global_default:
            section.pop('at', None)
        else:
            _projects(section).pop(project, None)
    update_settings(store, change)
    if host:
        return {'scope': 'host', 'host': host, 'handoff_at': None, 'settings_file': str(settings_path(store))}
    return {'scope': 'default' if global_default else 'project', 'root': project, 'handoff_at': None,
            'settings_file': str(settings_path(store))}


def handoff_mode(store):
    """'auto' unless set to 'tell'. The user, 2026-12-03: "가끔 /clear 하시면 이어서 작업이 됩니다. 이렇게만 하고 멈춰 있는
    경우가 있어. 질문을 기다리는 형태가 아니면 멈춰 있지 않도록 해." Where nothing can type (no cmux, tmux or mod) auto
    tells the user as tell does, so the default only stops asking where Orbit can do it itself."""
    return 'tell' if _section(read_settings(store)[0]).get('mode') == 'tell' else 'auto'


def background_on(store):
    """The background handoff through Orbit's Claude Code mod (default on; `cosmos-orbit context background off`
    makes Orbit ignore the mod and hand off by typing, as without it)."""
    return _section(read_settings(store)[0]).get('background') is not False


def set_background(store, on):
    update_settings(store, lambda section: section.__setitem__('background', bool(on)))
    return bool(on)


def set_handoff_mode(store, mode):
    if mode not in MODES:
        raise ValueError('The handoff mode is auto or tell')
    update_settings(store, lambda section: section.__setitem__('mode', mode))
    return mode


# ---------------------------------------------------------------- the mid-turn notice and the ceiling
#
# Measured 2026-11-18 (task 631fe2b8b0cf, Claude Code session c5c75fe8): the handoff point was 300k and the session
# was handed over at 677k. Orbit measured at prompt and Stop hooks only, and one 65-minute turn took the conversation
# from 185k (15:55) to 511k (17:00) unseen; its checkpoint recorded the stale 185k. After that every opportunity was
# deferred by a rule that has its own reason - 17:00 a question, 17:03 the review, 17:13 an unsure prompt, 17:36 and
# 17:37 prompts typed mid-turn, 17:41 an unprocessed requirement change at Stop, 17:52 the review again - until the
# first idle request that was not a question handed over at 18:17 in one second. Every gate postponed; none closed.
# Two answers, each with an off switch: the tool-call hook measures during a turn (midturn.py), and past the ceiling
# (built in: 1.5 x the session's handoff point, 300k -> 450k) no gate defers the handoff any more.

LIMIT_KEYS = ('midturn', 'ceiling', 'title')
MIDTURN_MODES = ('off', 'advise', 'block')     # block: past the ceiling a shell call other than Orbit's own is refused
BUILT_IN_LIMITS = {'midturn': 'advise', 'ceiling': '1.5x', 'title': 'keep'}   # title: title.py
LIMIT_ENV = {'midturn': 'ORBIT_HANDOFF_MIDTURN', 'ceiling': 'ORBIT_HANDOFF_CEILING', 'title': 'ORBIT_HANDOFF_TITLE'}
LIMIT_TABLE = 'handoff_sessions'
CEILING_KINDS = ('question', 'unsure')          # handed over too past the ceiling, with the end of the last answer


def midturn_value(value):
    """'off' | 'advise' | 'block' (on = advise), or None when it is not one."""
    if not isinstance(value, str):
        return None
    value = {'on': 'advise'}.get(value.strip().lower(), value.strip().lower())
    return value if value in MIDTURN_MODES else None


def ceiling_value(value):
    """('factor', 1.5) | ('tokens', 450000) | ('off', 0), or None when unreadable. A factor below 1 is not a ceiling."""
    if value is None or isinstance(value, (bool, list, dict)):
        return None
    text = str(value).strip().lower().replace(',', '').replace('_', '')
    if text in ('off', 'no', 'false', '0'):
        return ('off', 0)
    if text in ('on', 'yes', 'true', 'default'):
        return ('factor', 1.5)
    match = re.fullmatch(r'(\d+(?:\.\d+)?)\s*x', text)
    if match:
        factor = float(match[1])
        return ('factor', factor) if 1.0 <= factor <= 10.0 else None
    try:
        tokens = parse_tokens(text)
    except ValueError:
        return None
    return ('tokens', tokens) if tokens else ('off', 0)


def ceiling_text(spec):
    if not spec or spec[0] == 'off':
        return 'off'
    return ('%gx' % spec[1]) if spec[0] == 'factor' else '%dk' % round(spec[1] / 1000)


def limits_effective(store, session=None, environ=None, data=None):
    """The mid-turn mode, the ceiling and whether a fresh session keeps the name, as they apply to a session, each
    with where it came from. Winner first, as for offload: this session (`cosmos-orbit context midturn|ceiling|title …
    --session`) → ORBIT_HANDOFF_MIDTURN / ORBIT_HANDOFF_CEILING / ORBIT_HANDOFF_TITLE → settings.json "handoff"
    (`--global`) → built in (advise, 1.5x, keep)."""
    from .offload import session_override
    from .title import mode_value as title_value
    env = os.environ if environ is None else environ
    section = _section(read_settings(store)[0] if data is None else data)
    override = session_override(store, session, LIMIT_TABLE)
    result = {}
    for key, read in (('midturn', midturn_value), ('ceiling', ceiling_value), ('title', title_value)):
        candidates = [(read(override.get(key)), 'session'), (read(env.get(LIMIT_ENV[key]) or None), 'environment'),
                      (read(section.get(key)), 'global'), (read(BUILT_IN_LIMITS[key]), 'built-in')]
        result[key], result[key + '_source'] = next((v, s) for v, s in candidates if v is not None)
    return result


def ceiling_tokens(limit, spec):
    """The ceiling for a session whose handoff point is `limit`; 0 when off. An absolute ceiling below the point is
    the point itself: past it nothing waits."""
    if not limit or not spec or spec[0] == 'off':
        return 0
    if spec[0] == 'factor':
        return int(limit * spec[1])
    return max(int(spec[1]), int(limit))


def set_limit(store, key, value, scope, session=None):
    """Write the mid-turn mode, the ceiling or the title setting at one scope ('session' or 'global'); 'reset'
    removes it there."""
    if key not in LIMIT_KEYS:
        raise ValueError('The setting is midturn, ceiling or title')
    reset = str(value).strip().lower() == 'reset'
    if not reset:
        if key == 'midturn':
            if midturn_value(value) is None:
                raise ValueError('The mid-turn notice is on, off, advise or block')
            value = midturn_value(value)
        elif key == 'title':
            from .title import mode_value as title_value
            if title_value(value) is None:
                raise ValueError('The title setting is keep (on) or off')
            value = title_value(value)
        else:
            spec = ceiling_value(value)
            if spec is None:
                raise ValueError('Give the ceiling as a factor of the handoff point (1.5x, at least 1x), a token '
                                 'count of at least 20k (450k), or off')
            value = ceiling_text(spec) if spec[0] != 'tokens' else spec[1]

    def change(section):
        if reset:
            section.pop(key, None)
        else:
            section[key] = value
    if scope == 'global':
        update_settings(store, change)
        return {'scope': 'global', key: None if reset else value, 'settings_file': str(settings_path(store))}
    if not session:
        raise ValueError('No session here; add --global, or --session ID')
    from .offload import _write_session, session_override
    data = dict(session_override(store, session, LIMIT_TABLE))
    change(data)
    _write_session(store, session, data, LIMIT_TABLE)
    return {'scope': 'session', 'session': session, key: None if reset else value}


def limits_view(store, session=None, how=None, host=None, root=None, environ=None):
    """What `cosmos-orbit context` shows for the two: what applies here, from where, at every scope."""
    from .offload import session_override
    env = os.environ if environ is None else environ
    data, _ = read_settings(store)
    section = _section(data)
    here = limits_effective(store, session, env, data)
    override = session_override(store, session, LIMIT_TABLE) if session else {}
    point = None
    if root is not None:
        threshold, _ = resolve_threshold(store, root, host)
        point = host_cap(threshold, host, CODEX_WINDOW if host == 'codex' else None)
    return {'midturn': {'here': here['midturn'], 'source': here['midturn_source'], 'session': override.get('midturn'),
                        'environment': env.get(LIMIT_ENV['midturn']), 'global': section.get('midturn'),
                        'built_in': BUILT_IN_LIMITS['midturn'],
                        'set': 'cosmos-orbit context midturn on|off|block|reset [--session [ID] | --global]'},
            'ceiling': {'here': ceiling_text(here['ceiling']), 'source': here['ceiling_source'],
                        'tokens': ceiling_tokens(point, here['ceiling']) if point else None, 'point': point,
                        'session': override.get('ceiling'), 'environment': env.get(LIMIT_ENV['ceiling']),
                        'global': section.get('ceiling'), 'built_in': BUILT_IN_LIMITS['ceiling'],
                        'set': 'cosmos-orbit context ceiling 1.5x|450k|off|reset [--session [ID] | --global]'},
            'title': {'here': here['title'], 'source': here['title_source'], 'session': override.get('title'),
                      'environment': env.get(LIMIT_ENV['title']), 'global': section.get('title'),
                      'built_in': BUILT_IN_LIMITS['title'],
                      'set': 'cosmos-orbit context title keep|off|reset [--session [ID] | --global]'},
            'session': session, 'session_from': how}


def limit_problems(section, environ=None):
    env = os.environ if environ is None else environ
    problems = []
    if section.get('midturn') is not None and midturn_value(section.get('midturn')) is None:
        problems.append('handoff.midturn = %r is not on, off, advise or block (ignored)' % (section.get('midturn'),))
    if section.get('ceiling') is not None and ceiling_value(section.get('ceiling')) is None:
        problems.append('handoff.ceiling = %r is not a factor (1.5x), a token count or off (ignored)' % (section.get('ceiling'),))
    from .title import mode_value as title_value
    if section.get('title') is not None and title_value(section.get('title')) is None:
        problems.append('handoff.title = %r is not keep or off (ignored)' % (section.get('title'),))
    for key, read in (('midturn', midturn_value), ('ceiling', ceiling_value), ('title', title_value)):
        if env.get(LIMIT_ENV[key]) and read(env.get(LIMIT_ENV[key])) is None:
            problems.append('%s=%r is not readable (ignored)' % (LIMIT_ENV[key], env.get(LIMIT_ENV[key])))
    return problems


def past_ceiling(store, data, session):
    """True when this session's conversation, as last measured, is at or past its ceiling. The measurement must be
    this session's and newer than its last compaction."""
    live = data.get('context_live') or {}
    if not session or live.get('session') != session or measured_before_compaction(live):
        return False
    tokens, limit = live.get('tokens'), live.get('limit')
    if not isinstance(tokens, int) or not limit:
        return False
    ceiling = ceiling_tokens(limit, limits_effective(store, session)['ceiling'])
    return bool(ceiling) and tokens >= ceiling


def ceiling_checkpoint(store, task, trigger):
    """Past the ceiling a missing checkpoint does not hold the handoff: Orbit writes one from the ledger, as before a
    native compaction (auto_checkpoint), so the handoff state becomes checkpointed. Returns the fresh task."""
    data = task['data']
    executor = data.get('executor_result') or {}
    remaining = [r for r in executor.get('remaining') or [] if r.strip()]
    prompts = data.get('prompts') or []
    next_step = ('; '.join(remaining) if remaining else
                 'Continue the latest request: ' + (prompts[-1]['text'] if prompts else data.get('goal') or task['prompt']))
    record_checkpoint(store, task['id'], next_step, by='orbit', kind='auto',
                      notes='Written by Orbit from the ledger (%s): the conversation was past its handoff ceiling and the '
                            'executor had written no checkpoint for this handoff.' % trigger)
    return store.get(task['id'])


def ceiling_takes_over(store, task):
    """True when, past the ceiling, the end of this turn leads to the handoff with nobody typing: auto mode, a host
    Orbit can clear, a terminal to type into (the supervisor's continue_in_fresh_context) and an open handoff of this
    session that a Stop can make ready. Gates that would send the session back to work give way only then."""
    data = task['data']
    live = data.get('context_live') or {}
    state = data.get('handoff_state') or {}
    session = live.get('session')
    if (handoff_mode(store) != 'auto' or data.get('host') not in ('claude', 'codex') or not session
            or state.get('session') != session
            or not (handoff_ready(state) or state.get('state') in ASK_STATES)):
        return False
    if not past_ceiling(store, data, session):
        return False
    from . import typist
    return bool(typist.detect())


ANSWER_CHARS = 3000   # the end of the last answer a question carried past the ceiling travels with


def last_answer(path, host, limit=ANSWER_CHARS):
    """The end of the session's last answer, from its own transcript, or None. A question refers to it."""
    if not path:
        return None
    try:
        from .routes import conversation
        turns, _ = conversation(path, host, turns=4, size=None)
    except Exception:  # noqa: BLE001 - the question still travels without it
        return None
    for role, text in reversed(turns):
        if role == 'assistant' and text.strip():
            text = text.strip()
            return text if len(text) <= limit else '…' + text[-(limit - 1):]
    return None


def previous_answer(data, session, transcript=None, host=None):
    """The end of `session`'s last answer: from its transcript when one is given and readable, else the one its last
    Stop recorded (supervision.record_stop), or None."""
    found = last_answer(transcript, host) if transcript else None
    if found:
        return found
    row = data.get('last_answer') or {}
    return row.get('text') if session and row.get('session') == session and row.get('text') else None


SCREEN_ANSWER_CHARS = 700   # the end of the previous answer shown again on screen in the conversation that took over


def answer_end(text, limit=SCREEN_ANSWER_CHARS):
    """The last `limit` characters of an answer, from the start of a line when one begins near the cut."""
    text = str(text or '').strip()
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    newline = cut.find('\n')
    if 0 <= newline < limit // 3:
        cut = cut[newline + 1:]
    return '…' + cut.lstrip()


def carried_full(data, session):
    """The whole carried message and the end of the answer it follows, for the session that receives it, once. The
    brief's CARRIED OVER line is cut at 1200 characters and the brief holds 2400 (attach.BRIEF_LIMIT), so a question
    carried past the ceiling travels beside the brief: the user's words must never be lost. Below the ceiling the end of
    the last answer travels the same way: the user's reply ("네 진행해") or the supervisor's continuation follows it."""
    carried = data.get('carried_prompt') or {}
    if not carried.get('text') or not session or carried.get('full_to'):
        return None
    if not carried.get('ceiling') and not carried.get('answer'):
        return None
    if session == carried.get('from_session') or carried.get('consumed_at') or carried.get('served_to') not in (None, session):
        return None
    if carried.get('ceiling'):
        head = ("[orbit] CARRIED OVER IN FULL - the user's message, word for word, sent just before this fresh context "
                '(the previous one was past its handoff ceiling):')
    elif carried.get('by') == 'supervisor':
        head = ('[orbit] CARRIED OVER - Orbit started this fresh context by itself to continue the work; the user asked '
                'nothing new:')
    else:
        head = "[orbit] CARRIED OVER IN FULL - the user's message, word for word, sent just before this fresh context:"
    lines = [head, carried['text']]
    if carried.get('answer'):
        lines += ['The end of the previous context\'s last answer, which the user read last and the message may refer to:',
                  carried['answer']]
    else:
        lines.append('(The previous answer could not be read from the transcript; the ledger and the checkpoint hold the work.)')
    return '\n'.join(lines)


def invitation_open(state, at=None):
    """A checkpointed handoff a fresh session may still take: not compacted, not adopted, not expired."""
    if (state or {}).get('state') not in INVITING_STATES:
        return False
    from datetime import datetime, timezone
    stamp = state.get('auto_at') or state.get('told_at') or state.get('checkpoint_at') or state.get('at')
    if not stamp:
        return True  # a record from before handoffs carried times: never expires, as before
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    current = at or datetime.now(timezone.utc)
    return (current - then).total_seconds() <= INVITE_TTL_SECONDS


def close_on_compaction(data, session):
    """The host compacted the session itself: that was the handoff. Close it and measure again from here."""
    live = data.get('context_live') or {}
    if session and live.get('session') == session:
        live['compacted_at'] = now()                     # checkpoints before it describe a context that is gone
    state = data.get('handoff_state') or {}
    if state.get('session') == session and state.get('state') in OPEN_STATES:
        state.update(state='compacted', compacted_at=now())
        return True
    return False


CODEX_WINDOW = 258_400  # what Codex reports (measured 2026-11-05); the view shows the point a Codex session gets


def threshold_view(store, root, host=None, session=None, how=None):
    tokens, source = resolve_threshold(store, root, host)
    data, problem = read_settings(store)
    section = _section(data)
    problems = [problem] if problem else []
    problems += limit_problems(section)
    projects = {}
    for project, value in _projects(section).items():
        projects[project] = _tokens(value)
        if projects[project] is None:
            problems.append('handoff.projects["%s"] = %r is not a token count (ignored)' % (project, value))
    default = _tokens(section.get('at'))
    if section.get('at') is not None and default is None:
        problems.append('handoff.at = %r is not a token count (ignored)' % (section.get('at'),))
    for name, value in _hosts(section).items():
        if name not in HOSTS:
            problems.append('handoff.hosts["%s"] is not claude or codex (ignored)' % name)
        elif _tokens(value) is None:
            problems.append('handoff.hosts["%s"] = %r is not a token count (ignored)' % (name, value))
    hosts = {}
    for name in HOSTS:
        configured, origin = resolve_threshold(store, root, name)
        row = {'handoff_at': configured, 'source': origin, 'built_in': HOST_DEFAULTS[name]}
        if name == 'codex':
            applied = window_cap(configured, CODEX_WINDOW)
            row.update(applied=applied, window=CODEX_WINDOW)
            if applied != configured:
                row['why'] = ('Codex compacts by itself near %dk of its %dk window; the point is capped at 80%% of the '
                              'window so the handoff comes first' % (245, CODEX_WINDOW // 1000))
        else:
            applied = host_cap(configured, name, None)
            if applied != configured:
                row.update(applied=applied, why=(
                    'Claude Code compacts by itself near %dk; the point is capped at %dk so the handoff comes first'
                    % (CLAUDE_COMPACTS_AT // 1000, CLAUDE_POINT_CAP // 1000)))
        hosts[name] = row
    if section.get('mode') is not None and section.get('mode') not in MODES:
        problems.append('handoff.mode = %r is not auto or tell (tell applies)' % (section.get('mode'),))
    path = settings_path(store)
    if session is None:
        from .offload import here_session
        session, _, how = here_session(store)
    limits = limits_view(store, session, how, host or 'claude', root)
    return {'here': {'handoff_at': tokens, 'source': source, 'off': tokens == 0, 'host': host}, 'hosts': hosts,
            'midturn': limits['midturn'], 'ceiling': limits['ceiling'], 'title': limits['title'],
            'session': {'id': limits['session'], 'from': limits['session_from']},
            'default': default if default is not None else DEFAULT_HANDOFF_AT, 'built_in': DEFAULT_HANDOFF_AT,
            'settings_file': {'path': str(path), 'exists': path.exists(), 'problems': problems},
            'projects': projects, 'min_growth': min_growth(),
            'environment': os.environ.get('ORBIT_HANDOFF_AT'),
            'handoff_mode': handoff_mode(store), 'background': background_on(store), 'typist': (__import__('harness.typist', fromlist=['detect']).detect() or {}).get('kind')}


def min_growth():
    try:
        return max(0, int(os.environ.get('ORBIT_HANDOFF_MIN_GROWTH', MIN_GROWTH)))
    except ValueError:
        return MIN_GROWTH


WINDOW_SHARE = 0.8  # of the model's window: hand off before the host compacts by itself near its window


def window_cap(threshold, window):
    """The handoff point for a session whose model window is known: min(setting, 80% of the window); 0 stays off.

    Measured 2026-11-05: Codex reports a 258,400-token window, below the 350k default, so a Codex session was never
    asked to hand off; it compacted by itself instead (five times in one session, no Codex handoff ever). Claude
    Code transcripts carry no window, so their setting stands as it is."""
    if not threshold or not isinstance(window, int) or window <= 0:
        return threshold
    return min(threshold, int(window * WINDOW_SHARE))


CLAUDE_COMPACTS_AT = 357_000  # the lowest of 13 Claude Code auto-compactions past 350k (357-375k, 2026-11-10..14)
CLAUDE_POINT_CAP = 300_000    # one long turn (tool output, images, queued prompts) must fit before that


def host_cap(threshold, host, window):
    """The point a session of this host gets: the model window caps it when the host reports one (Codex), and a
    Claude Code session, whose transcript carries no window, is capped below where Claude Code compacts by itself.

    Measured 2026-11-10..14 at the 350k point: 13 Claude Code compactions past it, 5 automatic handoffs. The
    handoff starts only after the turn ends (auto_handoff), and the host compacted 7-25k past the point inside
    that same turn - e.g. recommended at 357,707 while the user queued three prompts, compacted 48 s later."""
    threshold = window_cap(threshold, window)
    if threshold and host == 'claude':
        return min(threshold, CLAUDE_POINT_CAP)
    return threshold


# A handoff this session already finished does not hold its next one. 'adopted' is the case that stuck (2026-11-04/09):
# a session handed off, a fresh one took the task, then the first session was used again (resumed in its pane, then
# compacted) — the ledger kept "this session: adopted" and the point never opened for it again, through 760k.
REOPENED_STATES = ('compacted', 'adopted')


def joined_limit(threshold, live):
    """The point for an attached session. A session the task joined already past the point hands off at the point:
    the growth guard is for a session that STARTS near it (a fresh one re-reading files), not for one the task met
    at 468k (2026-11-09: a new task attached to a running session, its point became 528k). Started sessions and
    the unattended loop keep the guard."""
    start = live.get('start')
    if threshold and live.get('joined') and isinstance(start, (int, float)) and start >= threshold:
        return threshold
    return limit_for_session(threshold, start)


def prospective_limit(store, task, session, host, tokens, window=None):
    """The handoff point observe() would give this session at `tokens`, computed without recording anything: the
    tool-call hook decides from it whether to speak, and writes to the ledger only when it does."""
    live = task['data'].get('context_live') or {}
    threshold, _ = resolve_threshold(store, task['workspace'], host)
    capped = host_cap(threshold, host, window if window is not None else live.get('window'))
    if live.get('session') != session:
        live = {'joined': True, 'start': tokens}           # observe would meet this session now, mid-conversation
    elif live.get('start') is None or (live.get('tokens') and tokens < live['tokens'] * 0.6):
        live = dict(live, start=tokens)                    # first size, or a compaction observe would see
    return joined_limit(capped, live)


def limit_for_session(threshold, start):
    """The point at which this session should hand off; 0 when handoff is off."""
    if not threshold:
        return 0
    return max(threshold, (start or 0) + min_growth())


# ---------------------------------------------------------------- measurement

def tail_lines(path, limit=TAIL_BYTES):
    with open(path, 'rb') as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - limit))
        data = stream.read()
    lines = data.decode('utf-8', 'replace').splitlines()
    return lines[1:] if size > limit else lines


# Rows of a Claude Code transcript that a turn does not begin with: commands typed at an idle input, and their output.
NO_TURN = ('<command-', '<local-command', '<bash-', 'Caveat: ')
TURN_ENDS = ('stop_hook_summary', 'turn_duration')


def turn_at_work(path=None, since=None, lines=None):
    """True when the end of a Claude Code transcript shows a turn that has not ended. False when it ended, or no row says.
    `since`: when the session last stopped (the ledger's time): a row from before it belongs to the turn that stopped,
    also while the host has not written that turn's summary yet.

    A teammate's message, and at times a background task's notification, starts a turn without a prompt hook, so the
    ledger still said "stopped" and the user's next message, typed into that turn, was held for a handoff whose /clear
    only waited behind it: 4 of the 7 failed handoffs of 2026-12-22 and 23 (the other 3: mod_inflight). The host writes
    each message as it comes and a summary when the Stop hooks ran, so the last of these rows tells."""
    if lines is None:
        try:
            lines = tail_lines(path, 1_000_000)
        except (OSError, TypeError):
            return False
    for line in reversed(lines):
        if '"type":"assistant"' not in line and '"type":"user"' not in line and '"type":"system"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get('isSidechain'):
            continue
        if row.get('type') == 'system':
            if row.get('subtype') in TURN_ENDS:
                return False
            continue
        if since and (row.get('timestamp') or '').replace('Z', '+00:00') <= since:
            return False
        if row.get('type') == 'assistant':
            return not row.get('isApiErrorMessage')      # a turn that an API error ended runs no Stop hook
        if row.get('type') != 'user' or row.get('isCompactSummary') or row.get('isVisibleInTranscriptOnly'):
            continue
        content = (row.get('message') or {}).get('content')
        if isinstance(content, list):
            if any(isinstance(part, dict) and part.get('type') == 'tool_result' for part in content):
                return True
            content = ' '.join(part.get('text') or '' for part in content if isinstance(part, dict))
        text = str(content or '').strip()
        if text.startswith('[Request interrupted'):
            return False
        if text.startswith('Stop hook feedback'):
            return True
        if text and not row.get('isMeta') and not text.startswith(NO_TURN):
            return True
    return False


def measure_transcript(path, limit=TAIL_BYTES, sidechain=False):
    """Latest context size in a Claude Code transcript or a Codex rollout file; None when unknown. `limit`: how much
    of the end is read (the tool-call hook tries a short end first, midturn.py). `sidechain`: the file is a
    subagent's own transcript, where every line is marked isSidechain (teammates.py)."""
    try:
        lines = tail_lines(path, limit)
    except OSError:
        return None
    for line in reversed(lines):
        if '"compact_boundary"' in line:
            try:
                boundary = json.loads(line).get('subtype') == 'compact_boundary'
            except ValueError:
                boundary = False
            if boundary:
                # Claude Code compacted after its last reply: that reply's size describes a context that is gone
                # (2026-11-14: read again at session start, 361,821 asked for a second handoff of a 125k session)
                return None
            continue
        if '"usage"' in line and '"assistant"' in line:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get('type') != 'assistant' or (event.get('isSidechain') and not sidechain):
                continue
            message = event.get('message') or {}
            usage = message.get('usage') or {}
            tokens = sum(usage.get(k) or 0 for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))
            if tokens > 0:
                return {'tokens': tokens, 'source': 'claude_transcript', 'model': message.get('model'), 'window': None}
        elif '"token_count"' in line:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            payload = event.get('payload') or {}
            if event.get('type') != 'event_msg' or payload.get('type') != 'token_count':
                continue
            info = payload.get('info') or {}
            tokens = (info.get('last_token_usage') or {}).get('total_tokens')
            if isinstance(tokens, int) and tokens > 0:
                return {'tokens': tokens, 'source': 'codex_rollout', 'model': None, 'window': info.get('model_context_window')}
    return None


def measure(payload, host):
    path = payload.get('transcript_path')
    if path and Path(path).is_file():
        found = measure_transcript(path)
        if found:
            return found
    if host == 'codex' and payload.get('session_id'):
        from .context import codex_measurement
        found = codex_measurement(payload['session_id'])
        if found.get('tokens'):
            return dict(found, source='codex_session', model=None)
    return None


# ---------------------------------------------------------------- attached sessions

def observe(store, task, payload, host, event, source=None):
    """Record the session's context size, session changes and the handoff point. Returns the fresh task."""
    measured = measure(payload, host)
    session = payload.get('session_id')
    root = Path(task['workspace'])
    threshold, threshold_source = resolve_threshold(store, root, host)
    with store.lock('task:' + task['id']):
        task = store.get(task['id'])
        data = task['data']
        live = data.setdefault('context_live', {})
        log = data.setdefault('session_log', [])
        kind, payload_out = None, {}
        if session and live.get('session') and session != live['session']:
            if log and log[-1].get('session') == live['session']:
                log[-1].update(ended=now(), peak=live.get('peak'))
            payload_out = {'from': live['session'], 'to': session, 'from_peak': live.get('peak'),
                           'reason': source or event, 'checkpoint': bool(_checkpoint_since(data, (log[-1] if log else {}).get('started')))}
            kind = 'session_rotated'
            live.clear()
        if session and not live.get('session'):
            # joined: this task first met the session already running (a prompt or stop, or the session came back),
            # not at its start — its first size is where the task came in, not where the session began.
            live.update(session=session, started=now(), start=None, peak=0, joined=event != 'session-start')
            log.append({'session': session, 'started': live['started'], 'start': None, 'peak': 0, 'reason': source or event})
            del log[:-20]
            kind = kind or 'session_observed'
        if measured:
            tokens = measured['tokens']
            previous = live.get('tokens')
            if previous and tokens < previous * 0.6 and kind != 'session_rotated':
                kind, payload_out = 'compacted', {'trigger': 'observed', 'from': previous, 'to': tokens}
                live['start'] = tokens
                data['context_dropped'] = True
                close_on_compaction(data, live.get('session'))
            if live.get('start') is None:
                live['start'] = tokens
                if log and log[-1].get('session') == live.get('session'):
                    log[-1]['start'] = tokens
            moved = previous is None or abs(tokens - previous) >= RECORD_STEP
            live.update(tokens=tokens, at=now(), source=measured['source'], window=measured.get('window'),
                        model=measured.get('model') or live.get('model'), peak=max(live.get('peak') or 0, tokens))
            if log and log[-1].get('session') == live.get('session'):
                log[-1]['peak'] = live['peak']
            kind = kind or ('context_measured' if moved else None)
        capped = host_cap(threshold, host, live.get('window'))
        live.update(threshold=capped, threshold_source='window' if capped != threshold else threshold_source,
                    configured_threshold=threshold, limit=joined_limit(capped, live))
        state = data.get('handoff_state') or {}
        if (live.get('limit') and live.get('tokens') and live['tokens'] >= live['limit'] and not measured_before_compaction(live)
                and (state.get('session') != live.get('session') or state.get('state') in REOPENED_STATES)
                and task['status'] not in ('stalled', 'interrupted', 'closed')):
            ready = ready_checkpoint(data, live, state)
            data['handoff_state'] = {'session': live.get('session'), 'state': 'checkpointed' if ready else 'recommended',
                                     'tokens': live['tokens'], 'limit': live['limit'], 'at': now()}
            if ready:
                data['handoff_state']['checkpoint_at'] = ready['at']
            kind, payload_out = 'handoff_recommended', {'tokens': live['tokens'], 'limit': live['limit'],
                                                        'threshold_source': threshold_source,
                                                        'checkpoint_at': ready['at'] if ready else None}
        if kind:
            store.save(task, task['status'], kind, dict(payload_out, tokens=live.get('tokens'), session=live.get('session'), layer='context'))
    return task


def measured_before_compaction(live):
    """The size on record was read before the session's last compaction: it describes a context that is gone.
    2026-11-14: right after Claude Code compacted, the session start read the old 361,821 again and a second handoff
    was recommended for a session the host had just shrunk to 125k."""
    compacted = live.get('compacted_at')
    return bool(compacted and (not live.get('at') or live['at'] < compacted))


READY_FRACTION = 0.9  # a checkpoint written this close to the point describes the context the handoff leaves


def ready_checkpoint(data, live, state):
    """The checkpoint this session wrote just before the handoff point, or None. It counts as the handoff's own when
    the executor wrote it in this session, after the session's last compaction, at READY_FRACTION of the point or
    more: asking for another one costs the user a turn. Observed 2026-11-05: a checkpoint at 12:18 (341k, point
    350k); the go-ahead at 12:20 crossed the point and was only 'recommended', so the user had to send again."""
    session = live.get('session')
    limit = live.get('limit') or 0
    since = max(live.get('started') or '', live.get('compacted_at') or '',
                (state.get('compacted_at') or '') if state.get('session') == session else '')
    for row in reversed(data.get('checkpoints') or []):
        if row.get('at', '') < since:
            break
        if (row.get('session') == session and row.get('kind') == 'executor' and isinstance(row.get('tokens'), int)
                and limit and row['tokens'] >= READY_FRACTION * limit):
            return row
    return None


def _checkpoint_since(data, stamp):
    rows = data.get('checkpoints') or []
    if not stamp:
        return rows[-1] if rows else None
    return next((row for row in reversed(rows) if row.get('at', '') >= stamp), None)


def record_checkpoint(store, task_id, next_step, notes='', files=(), by=None, kind='executor',
                      now_text='', keep=(), shifts=(), retire=()):
    """The executor's working-memory snapshot: what the ledger cannot know. Bounded; no file contents.

    Every checkpoint also carries the handoff summary (consolidate): the session's --now/--keep/--shift, checked
    against the previous summary, or one Orbit builds from the ledger when the session wrote none."""
    next_step = (next_step or '').strip()
    if not next_step:
        raise ValueError('Give the next concrete step with --next')
    with store.lock('task:' + task_id):
        task = store.get(task_id)
        data = task['data']
        root = Path(task['workspace']).resolve()
        listed = []
        for name in list(files)[:20]:
            target = (root / name).resolve()
            if not target.is_relative_to(root):
                raise ValueError('Checkpoint files must be inside the workspace: ' + name)
            listed.append({'path': str(target.relative_to(root)), 'exists': target.is_file()})
        changed = []
        base = (data.get('development') or {}).get('base')
        if base:
            try:
                result = subprocess.run(['git', '-C', str(root), 'diff', '--name-only', base, '--'], capture_output=True, text=True, timeout=10)
                untracked = subprocess.run(['git', '-C', str(root), 'ls-files', '--others', '--exclude-standard'], capture_output=True, text=True, timeout=10)
                changed = sorted({p for p in (result.stdout + untracked.stdout).splitlines() if p})[:40]
            except (OSError, subprocess.TimeoutExpired):
                changed = []
        live = data.get('context_live') or {}
        from .consolidate import write as write_summary
        summary = write_summary(data, task, now_text, keep, shifts, retire)
        row = {'at': now(), 'by': by or data.get('host') or task['provider'], 'kind': kind,
               'next': next_step[:1200], 'notes': (notes or '').strip()[:2000], 'files': listed,
               'changed': changed, 'tokens': live.get('tokens'), 'session': live.get('session'),
               'turn': data.get('turns', 0)}
        summary['at'] = row['at']
        row['summary'] = summary
        rows = data.setdefault('checkpoints', [])
        rows.append(row)
        del rows[:-10]
        state = data.get('handoff_state') or {}
        if state.get('state') in ('recommended', 'asked'):
            state['state'] = 'checkpointed'
            state['checkpoint_at'] = row['at']
        store.save(task, task['status'], 'checkpoint_recorded',
                   {'kind': kind, 'tokens': row['tokens'], 'files': len(listed), 'changed': len(changed), 'layer': 'context',
                    'summary_by': summary['by'], 'keep': len(summary['keep']), 'shifts': len(summary['shifts']),
                    'warnings': len(summary['warnings'])})
    try:
        from .attach import write_handoff
        write_handoff(store, store.get(task_id), store.home / 'runs' / task_id / 'handoff.md')
    except (OSError, ValueError, RuntimeError):
        pass
    return row


def auto_checkpoint(store, task, trigger):
    """Before native compaction: keep a ledger-built checkpoint when the executor wrote none this session."""
    data = task['data']
    live = data.get('context_live') or {}
    if _checkpoint_since(data, live.get('started')):
        return None
    executor = data.get('executor_result') or {}
    remaining = [r for r in executor.get('remaining') or [] if r.strip()]
    prompts = data.get('prompts') or []
    next_step = ('; '.join(remaining) if remaining else
                 'Continue the latest request: ' + (prompts[-1]['text'] if prompts else data.get('goal') or task['prompt']))
    return record_checkpoint(store, task['id'], next_step,
                             notes='Written by Orbit from the ledger before native compaction (%s); the executor wrote no checkpoint this session.' % trigger,
                             by='orbit', kind='auto')


ASK_STATES = ('recommended', 'asked')  # past the point, no checkpoint for this handoff yet


def auto_handoff(store, task, session, text, kind, host, closed=False, terminal=None, spawn=None, during_turn=False,
                 transcript=None, typing=False, own=None):
    """Auto mode: the user's next request after a checkpointed handoff starts the fresh context by itself.

    The request is carried in the ledger, the prompt is blocked here, and a detached typist types /clear and one
    fixed line; the fresh session takes the task over and finds the request in its brief. Claude Code and Codex
    (both keep a prompt hook's block), only in cmux or tmux (something can type), only a request or a go-ahead: a
    question about the last answer needs that answer, so it is answered in place and the next request hands off.
    Never during a turn: a prompt typed while the session works goes into that turn, and keys typed then wait in
    the host's input queue (2026-11-05: the blocked request was lost to that turn and the queued /clear ran four
    minutes later, after the typist had given up). The handoff waits for the first request after the turn ends.

    Past the ceiling (past_ceiling) the first prompt at an idle input line hands off whatever it is: a question or an
    unsure message travels with the end of the last answer it may refer to (carried_full gives both to the fresh
    session beside its brief), and a missing checkpoint no longer holds it: Orbit writes one from the ledger. 2026-11-18:
    a question at 17:00 and an unsure prompt at 17:13 were answered in a 511k+ context, and the session reached 677k.
    During a turn it still waits (the 2026-11-05 rule above): the tool-call notice (midturn.py) ends that turn.

    Never while the user is typing, past the ceiling too. 2026-12-23 09:49 KST: a helper's message reached an idle 332k
    session while the user was putting an answer together in its input; Orbit handed off on it, and the answer was
    erased with the input. The user asked that a handoff stop before it starts while they are typing. The message goes
    through and the handoff waits for the next occasion, at the latest the user's own message, which is then carried
    (or two minutes with the draft untouched: supervision.hand_off_with_draft). `typing`: the mod
    read a draft in the input just before this prompt. Never while they are
    dictating either, their own request included (dictating). `own`: the user sent this prompt (None: judged by its kind);
    without the mod, the pane is read when they did not.
    Returns the hook reply, or None to let the prompt through."""
    own = kind != 'agent' if own is None else own
    if closed or host not in ('claude', 'codex') or handoff_mode(store) != 'auto':
        return None
    state = task['data'].get('handoff_state') or {}
    if state.get('session') != session:
        return None
    if state.get('state') == 'auto' and not during_turn and _within(state.get('auto_at'), INFLIGHT_SECONDS):
        return carry_inflight(store, task, session, text)
    ceiling = past_ceiling(store, task['data'], session)
    if kind not in ('requirement', 'trivial', 'agent') and not (ceiling and kind in CEILING_KINDS):
        return None
    if not handoff_ready(state) and not (ceiling and state.get('state') in ASK_STATES):
        return None
    if during_turn:
        return _defer(store, task, session, 'the prompt arrived during a turn; the next request after it hands off', ceiling)
    from . import typist
    terminal = typist.detect() if terminal is None else terminal
    # A retry types /clear itself where it can: the mod's attempt is the one that did not take effect (2026-11-24).
    mod = host == 'claude' and mod_present(store, session) and not (retry_ready(state) and terminal)
    if not terminal and not mod:
        return None
    if dictating(store, terminal) if host == 'claude' else spoken_turn(store.home):
        return _defer(store, task, session, 'the user is dictating; the next request hands off', ceiling)
    if typing or (host == 'claude' and not own and not mod_present(store, session) and not typist.input_free(terminal)):
        return _defer(store, task, session, 'the user is typing; the next request hands off', ceiling)
    if ceiling and state.get('state') in ASK_STATES:
        task = ceiling_checkpoint(store, task, 'prompt')
    # Below the ceiling too: the request may answer the last answer ("네 진행해" to "… 진행할까요?"), which the fresh
    # session never saw (2026-11-24 15:51 KST: it took 4 minutes to work out the question again and asked it twice).
    answer = previous_answer(task['data'], session, transcript, host)
    with store.lock('task:' + task['id']):
        task = store.get(task['id'])
        data = task['data']
        state = data.get('handoff_state') or {}
        if state.get('session') != session or not handoff_ready(state):
            return None
        _carry(data, _whole(store, task['id'], '', text), session, own=bool(own))
        if answer:
            data['carried_prompt']['answer'] = answer
        if ceiling:
            data['carried_prompt'].update(ceiling=True, kind=kind, answer=answer)
        attempt = _start_attempt(state)
        state.pop('by', None)
        state.update(state='auto', auto_at=now(), panel=(terminal or {}).get('target'))  # only this pane's session takes it
        store.save(task, task['status'], 'handoff_auto', dict({'terminal': (terminal or {}).get('kind'), 'mod': mod,
                                                               'layer': 'context'},
                                                              **({'ceiling': True, 'kind': kind} if ceiling else {}),
                                                              **({'attempt': attempt} if attempt > 1 else {})))
    # Only the user's own request comes back into the input when it is blocked (measured 2.1.355): after anyone else's,
    # ctrl+u could only erase what the user began to type.
    steps = typist.handoff_steps(host, typist.clear_presses(text) if own else 0, expect=text.split('\n')[0][:60],
                                 mod_grace=MOD_GRACE_SECONDS if mod else 0, request=text if own else '')
    (spawn or typist.spawn)(terminal, steps, store.home / 'hooks.log', home=store.home, task=task['id'])
    # Codex keeps its prompt hook's block (measured 0.166); its typist confirms the pane by the block on screen
    live = data.get('context_live') or {}
    if ceiling:
        return {'decision': 'block', 'reason': (
            HANDOFF_PREFIX + ' (context %s tokens, past its ceiling; handoff point %s). Your message is carried over '
            'word for word with the end of the last answer, and is answered there by itself; there is nothing to retype.'
            % (_k(live.get('tokens')), _k(state.get('limit'))))}
    return {'decision': 'block', 'reason': (
        HANDOFF_PREFIX + ' (context %s tokens >= handoff point %s). Your request is carried over '
        'and runs there by itself; there is nothing to retype.' % (_k(live.get('tokens')), _k(state.get('limit'))))}


def _defer(store, task, session, reason, ceiling):
    """The handoff was ready but waits: the ledger says why. Returns None, so the prompt goes through."""
    try:
        with store.lock('task:' + task['id']):
            current = store.get(task['id'])
            store.save(current, current['status'], 'handoff_deferred',
                       dict({'reason': reason, 'session': session, 'layer': 'context'},
                            **({'ceiling': True} if ceiling else {})))
    except (RuntimeError, ValueError):
        pass
    return None


READY_STATES = ('checkpointed', 'told')  # the handoff is ready and no one has started it yet
RETRY_LIMIT = 3          # automatic attempts at one handoff, the first included; after them the user is asked to /clear
INFLIGHT_SECONDS = 45    # an automatic handoff this recent is still under way (the typist gives up at 25 s, the mod at 20 s)
# The reason a message is blocked with while a handoff is under way. Never HANDOFF_PREFIX: the mod reads that one as
# "clear now" and would clear a second time.
INFLIGHT_PREFIX = 'Orbit: a handoff to a fresh context is under way'


def attempts(state):
    """Automatic attempts made at this handoff so far (a record from before they were counted holds one)."""
    if (state or {}).get('state') not in ('auto', 'auto_failed'):
        return 0
    return int(state.get('attempts') or 1)


def retry_ready(state):
    """A failed automatic /clear is tried again, RETRY_LIMIT attempts in all. 2026-11-24 14:15 KST: one failed attempt
    left the session asking the user for /clear at every stop until it reached 778k tokens (handoff point 300k)."""
    return (state or {}).get('state') == 'auto_failed' and attempts(state) < RETRY_LIMIT


def handoff_ready(state):
    """The handoff may start now: checkpointed or told and nobody started it, or it failed with attempts left."""
    return (state or {}).get('state') in READY_STATES or retry_ready(state)


def _start_attempt(state):
    """Count the attempt that starts now and clear the last one's claim. Returns its number."""
    attempt = attempts(state) + 1 if state.get('state') == 'auto_failed' else 1
    for key in ('claimed_by', 'claimed_at'):
        state.pop(key, None)                         # the mod or the typist claims each attempt anew
    state['attempts'] = attempt
    return attempt


def _within(stamp, seconds):
    from datetime import datetime, timezone
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds() <= seconds
    except (TypeError, ValueError):
        return False


def _carry(data, text, session, **extra):
    """Carry `text` to the fresh session. A request an earlier failed attempt carried, which no session has received,
    goes with it, ahead of the new one: a retry must not drop it."""
    old = data.get('carried_prompt') or {}
    state = data.get('handoff_state') or {}
    if (state.get('state') == 'auto_failed' and old.get('text') and old.get('from_session') == session
            and not old.get('served_to') and not old.get('consumed_at')):
        text = old['text'] if not text or text == old['text'] else old['text'] + '\n\n' + text
        if 'own' in extra:
            extra['own'] = bool(extra['own'] and old.get('own'))
    data['carried_prompt'] = dict({'text': text[:4000], 'at': now(), 'from_session': session}, **extra)


CARRIED_CHARS = 4000


def _whole(store, task_id, before, text):
    """`before` and a message added to it, within what a carried request may hold. A message too long for it (a
    teammate's report) is kept whole in the task's folder, and its beginning travels with the path."""
    if len(before) + len(text) <= CARRIED_CHARS:
        return before + text
    folder = store.home / 'runs' / task_id
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / ('inflight-%s.txt' % re.sub(r'\D', '', now())[:20])
    path.write_text(text, encoding='utf-8')
    path.chmod(0o600)
    note = '\n[… cut here; the whole message, %d characters: %s]' % (len(text), path)
    return before + text[:max(200, CARRIED_CHARS - len(before) - len(note))] + note


def mod_inflight(store, session, text):
    """The mod stopped a notification or a teammate's message that was about to start a turn in the session it is
    handing off; a prompt hook does not run for all of them. 3 of the 7 failed handoffs of 2026-12-22 and 23: one waited in the host's
    queue and ran a turn 20 to 90 ms after the request was blocked, and the /clear waited behind it. It goes along, as
    a prompt would (carry_inflight). True when it is carried; False: the mod lets it through."""
    binding = store.session_task(session) if session else None
    if not binding or not binding.get('task_id') or not (text or '').strip():
        return False
    try:
        return bool(carry_inflight(store, store.get(binding['task_id']), session, text.strip()))
    except (OSError, ValueError):
        return False


def carry_inflight(store, task, session, text):
    """A message that reaches the session while its automatic handoff is under way goes with the handoff, and the
    session stays idle. Let through, it starts a turn and the /clear lands in a busy session: 2026-11-24 14:15 KST,
    Orbit blocked a queued agent message to hand off, the next queued teammate message ran a turn 75 ms later, and
    the mod's /clear never took effect. Returns the hook reply, or None to let the message through."""
    try:
        with store.lock('task:' + task['id']):
            current = store.get(task['id'])
            data = current['data']
            state = data.get('handoff_state') or {}
            if state.get('state') != 'auto' or state.get('session') != session:
                return None
            carried = data.get('carried_prompt') or {}
            if carried.get('text') and carried.get('from_session') == session and not carried.get('served_to'):
                carried['text'] = _whole(store, task['id'], carried['text'] + '\n\n', text)
                carried['own'] = False                   # no longer the user's words alone (release_held)
            else:
                data['carried_prompt'] = {'text': _whole(store, task['id'], '', text), 'at': now(), 'from_session': session,
                                          'own': False}
            store.save(current, current['status'], 'handoff_inflight_carried',
                       {'session': session, 'chars': len(text), 'layer': 'context'})
    except (RuntimeError, ValueError):
        return None
    return {'decision': 'block', 'reason': INFLIGHT_PREFIX + '; this message goes with it to the fresh session. '
                                          'There is nothing to retype.'}
CONTINUE_TEXT = ('Continue the unfinished task. Orbit started this fresh context by itself because work remained '
                 'past the handoff point; the user asked nothing new.')


def continue_in_fresh_context(store, task, session, host, terminal, spawn=None, by_mod=False):
    """The supervisor's automatic handoff: work remains, the turn has ended and nobody typed. Caller holds the lock.

    The handoff used to start only from the user's next request (auto_handoff), so a session past the point with
    work left sat idle until the user came back: 2026-11-09, a Codex task for three hours (12:12-15:17 KST) and a
    Claude task for 25 minutes after the manager had decided "checkpoint, then continue in a fresh context". The
    user: when the work must go on, the handoff is automatic. A continuation request is carried instead of the
    user's, with the checkpoint's next step; the typist clears or opens a new conversation in this session's own
    pane, which the supervisor has just read as stopped with an empty input. Returns True when it started.

    `by_mod`: the input holds a draft the user left alone (supervision.hand_off_with_draft), so nothing can be typed. The
    mod that asked performs it (its /clear leaves the draft where it is); the typist only watches the takeover."""
    data = task['data']
    state = data.get('handoff_state') or {}
    if (not terminal or host not in ('claude', 'codex') or handoff_mode(store) != 'auto'
            or state.get('session') != session or not handoff_ready(state)):
        return False
    next_step = ((data.get('checkpoints') or [{}])[-1]).get('next')
    old = data.get('carried_prompt') or {}
    answer = old.get('answer') if old.get('from_session') == session and old.get('answer') else previous_answer(data, session)
    if retry_ready(state) and old.get('text') and old.get('from_session') == session and not old.get('served_to'):
        _carry(data, '', session, by='supervisor', own=old.get('own', False))   # the request the failed attempt carried is still the one to do
    else:
        data['carried_prompt'] = {'text': (CONTINUE_TEXT + (' Next step from the checkpoint: ' + next_step if next_step else ''))[:4000],
                                  'at': now(), 'from_session': session, 'by': 'supervisor'}
    if answer:
        data['carried_prompt']['answer'] = answer        # the report the user was reading: shown again after the clear
    attempt = _start_attempt(state)
    state.update(state='auto', auto_at=now(), panel=terminal.get('target'), by='supervisor')
    if by_mod:
        state.update(claimed_by='mod', claimed_at=now())
    store.save(task, task['status'], 'handoff_auto', dict({'terminal': terminal.get('kind'), 'mod': by_mod, 'by': 'supervisor',
                                                           'layer': 'context'}, **({'attempt': attempt} if attempt > 1 else {}),
                                                          **({'draft': True} if by_mod else {})))
    from . import typist
    # No ctrl+u: the input was just read empty, and erasing could only ever remove what the user began to type.
    steps = typist.handoff_steps(host, presses=0, settle=0.3, expect=None, request='', mod_grace=MOD_GRACE_SECONDS if by_mod else 0)
    (spawn or typist.spawn)(terminal, steps, store.home / 'hooks.log', home=store.home, task=task['id'])
    return True


HANDOFF_PREFIX = 'Orbit: handing off to a fresh context'  # the block reason starts so; the mod reads it
MOD_GRACE_SECONDS = 3.0  # how long the typist waits for the Claude Code mod to take the handoff before it types
MOD_KEY = 'mod:claude:'


def mod_hello(store, session):
    """The Claude Code mod is loaded in this session (it says so once per session id): an automatic handoff here
    can run in the background, /clear and the carry line through the host's own API, nothing typed."""
    if session:
        store.preference(MOD_KEY + session, now())


def mod_present(store, session):
    return bool(session and background_on(store) and store.preference(MOD_KEY + session))


def spoken_turn(home):
    """True while Orbit itself listens to one spoken turn (cosmos-orbit listen, hold, walkie): its words are about to be
    typed into the pane the keyboard is in, whichever that is, so no handoff starts and no pane is typed into for one.
    A conversation left open does not count: it stays open for hours."""
    from . import listen
    return any(how in SPOKEN_TURNS for _, how in listen.running(home) + listen.writing(home))


def dictating(store, terminal=None, probe=None, parents=None, reader=None):
    """How it is known that the user is speaking into this Claude Code session now ('listen', 'microphone', 'screen'), or
    None. Called by the session's own hook or mod.

    Measured 2.1.355, 2026-12-23: a request a hook blocks comes back into the input, and that, or anything the mod writes
    there, ends the dictation: the words spoken after it are lost. So while someone speaks nothing is blocked to hand
    off and nothing is written. /clear itself leaves the dictation running. Three signs, the cheapest first: Orbit's own
    listening for one turn (it types into the pane the keyboard is in, which can be this one), the microphone running for
    this session's process (audio.speaking_here), and what the pane shows (wake.dictating: the moments before the
    microphone opens and after it closes)."""
    from . import audio, typist, wake
    if spoken_turn(store.home):
        return 'listen'
    if audio.speaking_here(probe=probe, parents=parents):
        return 'microphone'
    if terminal and wake.dictating((reader or typist.read_pane)(terminal, terminal['target'])):
        return 'screen'
    return None


SPOKEN_TURNS = ('hold', 'listen', 'walkie')  # a turn that ends; a conversation (continuous, pinned) stays open for hours
TYPING_KEY = 'typing:claude:'
TYPING_SECONDS = 10      # the prompt's own hook reads the word right after the mod gave it


def mod_typing(store, session):
    """The mod read a draft in the input as a prompt the user did not send arrived; that prompt's hook runs next.
    Returns whether a handoff waits for the draft (the mod then says so)."""
    if not session:
        return False
    store.preference(TYPING_KEY + session, now())
    binding = store.session_task(session)
    if not binding or not binding.get('task_id') or handoff_mode(store) != 'auto':
        return False
    state = store.get(binding['task_id'])['data'].get('handoff_state') or {}
    return state.get('session') == session and handoff_ready(state)


DRAFTS_KEPT = 20


def drafts_folder(store):
    """Where the mod writes the user's words before it writes over their input (one file each, the newest twenty)."""
    folder = store.home / 'drafts'
    folder.mkdir(mode=0o700, exist_ok=True)
    try:
        for old in sorted(folder.glob('*.txt'), key=lambda path: path.stat().st_mtime, reverse=True)[DRAFTS_KEPT:]:
            old.unlink()
    except OSError:
        pass                                             # another session's hello removed it first
    return str(folder)


def typing_told(store, session):
    """Whether the mod said so for the prompt being handled. Read once: it must not hold the user's own request back,
    which may follow within seconds."""
    said = store.preference(TYPING_KEY + session) if session else None
    if not said:
        return False
    with store.db:
        store.db.execute('DELETE FROM preferences WHERE key=?', (TYPING_KEY + session,))
    return _within(said, TYPING_SECONDS)


def claim_handoff(store, session, by):
    """Exactly one of the mod and the typist performs an automatic handoff. Returns (task id, '') when `by` holds
    it now (it took it, or held it already), else (None, why)."""
    if by == 'mod' and not background_on(store):
        return None, 'the background handoff is off (cosmos-orbit context background on)'
    binding = store.session_task(session) if session else None
    if not binding or not binding.get('task_id'):
        return None, 'the session has no task'
    with store.lock('task:' + binding['task_id'], timeout=2.0):
        task = store.get(binding['task_id'])
        state = task['data'].get('handoff_state') or {}
        if state.get('state') != 'auto' or state.get('session') != session:
            return None, 'no automatic handoff of this session is waiting'
        if state.get('claimed_by'):
            return (task['id'], '') if state['claimed_by'] == by else (None, 'taken by the ' + state['claimed_by'])
        state.update(claimed_by=by, claimed_at=now())
        store.save(task, task['status'], 'handoff_claimed', {'by': by, 'session': session, 'layer': 'context'})
        return task['id'], ''


def taken_over(store, task_id):
    """The session that took this task's handoff over, or None while none did. The mod submits the carry line only
    once one did: a carry line in a session that holds no task arrives with no request behind it (2026-11-07 16:57)."""
    try:
        task = store.get(task_id)
    except ValueError:
        return None
    state = task['data'].get('handoff_state') or {}
    fresh = state.get('adopted_by')
    if state.get('state') == 'adopted' and fresh and fresh != state.get('session'):
        return fresh
    return None


def typist_claim(store, task_id):
    """The typist's side of claim_handoff once its grace ran out: 'typist' when it may type, 'mod' when the mod
    took it first, None when no automatic handoff waits any more."""
    with store.lock('task:' + task_id, timeout=2.0):
        task = store.get(task_id)
        state = task['data'].get('handoff_state') or {}
        if state.get('claimed_by'):
            return state['claimed_by']
        if state.get('state') != 'auto':
            return None
        state.update(claimed_by='typist', claimed_at=now())
        store.save(task, task['status'], 'handoff_claimed', {'by': 'typist', 'layer': 'context'})
        return 'typist'


HELD_FOR_YOU = ('[orbit] This was held for a fresh context, but the session went back to work before the handoff began. It is '
                'for you now:\n\n')


def release_held(store, session, reason, by='mod'):
    """A turn began after the prompt was blocked and before /clear: the handoff ends here, waits for the next occasion,
    and what it held goes back to the session at work. A teammate's message starts such a turn past every hook (measured
    2.1.355), and the held request had no one to answer it: live, 2026-12-23 16:48 KST, nothing in two minutes. Returns
    {'text', 'as_user'} (the text None when it was Orbit's own continuation), or None when `by` holds no handoff."""
    binding = store.session_task(session) if session else None
    if not binding or not binding.get('task_id'):
        return None
    try:
        with store.lock('task:' + binding['task_id']):
            task = store.get(binding['task_id'])
            data = task['data']
            state = data.get('handoff_state') or {}
            if state.get('state') != 'auto' or state.get('session') != session or state.get('claimed_by') != by:
                return None
            before = attempts(state) - 1                 # this one never began
            for key in ('claimed_by', 'claimed_at', 'auto_at', 'attempts'):
                state.pop(key, None)
            state.update({'state': 'auto_failed', 'attempts': before} if before else {'state': 'checkpointed'})
            carried = data.get('carried_prompt') or {}
            text = None
            if (carried.get('text') and 'own' in carried and carried.get('from_session') == session
                    and not carried.get('served_to')):
                text = carried['text']
                carried.update(served_to=session, consumed_at=now())
            store.save(task, task['status'], 'handoff_deferred', {'reason': str(reason)[:200], 'session': session,
                                                                 'released': bool(text), 'layer': 'context'})
    except (RuntimeError, ValueError):
        return None
    as_user = bool(text and carried.get('own'))
    return {'text': text if as_user or not text else HELD_FOR_YOU + text, 'as_user': as_user}


def auto_failed(store, task_id, reason, at=None):
    """The typist could not hand off: fall back to telling. The request stays carried for a manual /clear. `at`: the
    attempt that failed, by its start; a later one is not its to end."""
    try:
        with store.lock('task:' + task_id):
            task = store.get(task_id)
            state = task['data'].get('handoff_state') or {}
            if state.get('state') == 'auto' and at in (None, state.get('auto_at')):
                state.update(state='auto_failed', failed_at=now())
                store.save(task, task['status'], 'handoff_auto_failed',
                           {'reason': str(reason)[:200], 'attempt': attempts(state), 'retry': retry_ready(state),
                            'layer': 'context'})
    except (RuntimeError, ValueError):
        pass


def mod_failed(store, session, reason):
    """The mod could not finish the handoff it took (its /clear was refused, or no fresh session took the task over):
    recorded now with the mod's own reason, not 25 s later as the typist's timeout, so the next attempt can start at
    the session's next stop. 2026-11-24 14:15 KST the ledger only said the takeover timed out. Returns the task id."""
    binding = store.session_task(session) if session else None
    if not binding or not binding.get('task_id'):
        return None
    try:
        task = store.get(binding['task_id'])
    except ValueError:
        return None
    state = task['data'].get('handoff_state') or {}
    if state.get('state') != 'auto' or state.get('session') != session or state.get('claimed_by') != 'mod':
        return None
    auto_failed(store, task['id'], 'mod: ' + str(reason))
    return task['id']


ADOPT_GRACE_SECONDS = 3.0  # the fresh session's own hook decides first; the typist steps in only after it


def adopt_in_panel(store, task_id, panel, grace=ADOPT_GRACE_SECONDS):
    """The typist's side of an auto handoff: True once the task is taken over in `panel`.

    Orbit typed /clear in that pane, so the session whose hooks appear there afterwards is the fresh one; a pane
    holds one session at a time. Its own SessionStart hook normally takes the task. When it did not (it was
    marked as having no task, or the task lock was busy that instant), the typist hands the task to it here,
    so the carry line follows. A session already working on another task of its own is never taken from it."""
    from .attach import NO_TASK, SESSION_LOCK_WAIT
    try:
        task = store.get(task_id)
    except ValueError:
        return False
    state = task['data'].get('handoff_state') or {}
    if state.get('state') == 'adopted':
        return True
    if state.get('state') != 'auto' or state.get('panel') != panel or not state.get('auto_at'):
        return False
    row = store.db.execute('SELECT session, at FROM terminals WHERE target=? AND session!=? AND at>=? '
                           'ORDER BY at DESC LIMIT 1', (panel, state.get('session') or '', state['auto_at'])).fetchone()
    if not row:
        return False                                     # nothing started in the pane yet
    fresh = row['session']
    bound = store.session_task(fresh)
    if bound and bound['task_id'] and bound['task_id'] != task_id:
        return False                                     # it works on a task of its own: never take that away
    if bound is None:
        from datetime import datetime, timezone
        try:
            first = datetime.fromisoformat(row['at'])
        except ValueError:
            return False
        if (datetime.now(timezone.utc) - first).total_seconds() < grace:
            return False                                 # its own hook may still be deciding
    try:
        with store.lock('task:' + task_id), store.lock('sessions:' + task_id, timeout=SESSION_LOCK_WAIT):
            task = store.get(task_id)
            state = task['data'].get('handoff_state') or {}
            if state.get('state') == 'adopted':
                return True
            if state.get('state') != 'auto' or state.get('panel') != panel:
                return False
            bound = store.session_task(fresh)
            if bound and bound['task_id'] not in (NO_TASK, task_id):
                return False
            state.update(state='adopted', adopted_by=fresh, adopted_from='auto')
            store.save(task, task['status'], 'handoff_adopted', {'session': fresh, 'by': 'typist', 'layer': 'context'})
            store.bind_session(fresh, task_id, (bound or {}).get('workspace') or task['workspace'])
            if state.get('session') and state['session'] != fresh:
                store.end_session(state['session'])
            return True
    except (RuntimeError, ValueError):
        return False                                     # busy this instant: the typist asks again


def held_back(data, session):
    """True when the carried request belongs back to the session it came from: the automatic /clear failed and
    that session ran another turn, so it does the request itself (2026-11-05: the old session did it, and the
    fresh session four minutes later was still told to do it 'now')."""
    state = data.get('handoff_state') or {}
    carried = data.get('carried_prompt') or {}
    return bool(session and session == carried.get('from_session') and state.get('state') == 'auto_failed'
                and state.get('session') == session)


def stale_adoption(store, task, session, text, at=None):
    """True when `session` took this task over at its start, never ran a turn for it, and its first request comes
    after an invitation would have expired (INVITE_TTL_SECONDS): that request is not this task's.

    Observed 2026-11-05: a fresh session took the harness task at 11-04 14:54 (after a failed automatic /clear) and
    sat idle for twenty hours. The next morning the user used that pane for unrelated product work; every request
    was recorded as a correction of the harness task, the stop guard demanded harness claims, and the 11:49 handoff
    carried the harness goal. A session that worked on its task keeps it however long it pauses; Orbit's own lines
    (the carry line, continuations, wakes) always continue it."""
    from . import typist
    from .requirements import classify
    from .supervision import RESUME_LINE
    from .wake import WAKE_LINE
    text = (text or '').strip()
    if not session or not text or text.startswith('/') or text in (typist.CARRY_LINE, RESUME_LINE, WAKE_LINE):
        return False
    if classify(text) == 'system':
        return False
    data = task['data']
    state = data.get('handoff_state') or {}
    if state.get('state') != 'adopted' or state.get('adopted_by') != session:
        return False
    if any(p.get('session') == session for p in data.get('prompts') or []):
        return False                                     # it worked on the task: it keeps it
    binding = store.session_task(session)
    if not binding or binding.get('task_id') != task['id'] or not binding.get('at'):
        return False
    from datetime import datetime, timezone
    try:
        bound = datetime.fromisoformat(binding['at'])
    except ValueError:
        return False
    return ((at or datetime.now(timezone.utc)) - bound).total_seconds() > INVITE_TTL_SECONDS


def release_adoption(store, task_id, session, root):
    """Free an idle takeover (stale_adoption): the session gets no task (its request starts its own), and the task
    keeps its ledger and checkpoint without an open invitation, so the same pane's next /clear does not take it
    again. Returns True when released."""
    from .attach import NO_TASK
    with store.lock('task:' + task_id):
        task = store.get(task_id)
        state = task['data'].get('handoff_state') or {}
        if state.get('state') != 'adopted' or state.get('adopted_by') != session:
            return False
        binding = store.session_task(session) or {}
        state.update(state='released', released_at=now(), released_from=session)
        store.save(task, task['status'], 'adoption_released',
                   {'session': session, 'bound_at': binding.get('at'), 'layer': 'context',
                    'reason': 'took the task at its start, ran no turn for it, and its first request came after the '
                              'invitation would have expired; that request starts its own task'})
        store.bind_session(session, NO_TASK, root)
    return True


def mark_carried_served(store, task, session, turn=False, full=False):
    """The session has received the carried request in its brief: no other session receives it again. `turn`: it
    arrived with a prompt, so that prompt's turn is the one that does it (see carried_turn). `full`: the whole message
    went with it (carried_full), which is given once."""
    carried = task['data'].get('carried_prompt') or {}
    if not carried.get('text') or not session or (carried.get('served_to') and not full):
        return
    if session == carried.get('from_session') and not held_back(task['data'], session):
        return
    try:
        with store.lock('task:' + task['id']):
            current = store.get(task['id'])
            row = current['data'].get('carried_prompt') or {}
            if row.get('at') != carried.get('at'):
                return
            changed = False
            if full and row.get('served_to') in (None, session) and not row.get('full_to'):
                row['full_to'] = session
                changed = True
            if not row.get('served_to'):
                row['served_to'] = session
                if turn:
                    row['turn_at'] = now()
                changed = True
            if changed:
                store.save(current, current['status'], 'carried_prompt_served',
                           dict({'session': session, 'layer': 'context'}, **({'full': True} if full else {})))
    except (RuntimeError, ValueError):
        pass


def carried_turn(store, task, session):
    """A prompt from the session that received the carried request. Its first prompt (the carry line, or the user's
    own) runs the turn that does the request; any later prompt means that turn is over, so later briefs no longer
    say 'do it now' (2026-11-05: received at 11:01, done, and still 'do it now' in the 12:20 brief). Returns the
    fresh task."""
    carried = task['data'].get('carried_prompt') or {}
    if not carried.get('text') or not session or carried.get('served_to') != session or carried.get('consumed_at'):
        return task
    try:
        with store.lock('task:' + task['id']):
            current = store.get(task['id'])
            row = current['data'].get('carried_prompt') or {}
            if row.get('at') != carried.get('at') or row.get('served_to') != session or row.get('consumed_at'):
                return current
            if row.get('turn_at'):
                row['consumed_at'] = now()
                store.save(current, current['status'], 'carried_prompt_consumed', {'session': session, 'layer': 'context'})
            else:
                row['turn_at'] = now()                   # this prompt's turn does it: its brief still carries it
                store.save(current, current['status'], 'carried_prompt_turn', {'session': session, 'layer': 'context'})
            return current
    except (RuntimeError, ValueError):
        return task


def takeover_notice(store, session, host):
    """The lines the user sees once when a fresh conversation took a task over by a handoff: which task, from how
    large a conversation, the checkpoint it starts from and the request that came with it. Without them the screen
    after /clear showed only the carry line, or nothing at all after a manual /clear, and the user could not tell the
    handoff had worked: 2026-11-24 15:56 KST they typed "이어 받았어." themselves to start the fresh session. Given at
    the session's first prompt (the carry line, or the user's own): Claude Code 2.1.331 shows the systemMessage of a
    prompt hook and of a Stop, but not of a SessionStart after /clear (measured: .orbit-evidence d27_shows_probe.sh).
    Once per session; Codex is left as it was."""
    if host != 'claude' or not session:
        return None
    binding = store.session_task(session)
    if not binding or not binding.get('task_id'):
        return None
    try:
        with store.lock('task:' + binding['task_id'], timeout=2.0):
            task = store.get(binding['task_id'])
            data = task['data']
            state = data.get('handoff_state') or {}
            if state.get('state') != 'adopted' or state.get('adopted_by') != session or state.get('announced_to') == session:
                return None
            log = data.get('session_log') or []
            before = next((row for row in reversed(log) if row.get('session') == state.get('session')), {})
            checkpoint = (data.get('checkpoints') or [None])[-1]
            carried = data.get('carried_prompt') or {}
            head = 'Orbit: this conversation took over task %s from the previous one' % task['id']
            if before.get('peak'):
                head += ' (%s tokens)' % _k(before['peak'])
            lines = [head + '.']
            if checkpoint:
                lines.append('Checkpoint %s · next: %s' % (_local(checkpoint['at']), _one(checkpoint['next'], 160)))
            if (carried.get('text') and not carried.get('consumed_at') and carried.get('from_session') != session
                    and carried.get('served_to') in (None, session)):
                lines.append('Carried over: ' + _one(carried['text'], 160))
            else:
                lines.append('Nothing was carried over; the task goes on from the checkpoint.')
            # The answer the user was reading when the screen cleared, often a question or a proposal at its end
            # (2026-11-24 15:51 KST: "… 진행할까요?" cleared 1.2 s after it was written).
            previous = state.get('session')
            answer = (carried.get('answer') if carried.get('answer') and carried.get('from_session') == previous
                      else previous_answer(data, previous))
            if answer:
                lines += ['The previous answer ended with:', answer_end(answer)]
            state['announced_to'] = session
            store.save(task, task['status'], 'takeover_announced', {'session': session, 'layer': 'context'})
            return '\n'.join(lines)
    except (RuntimeError, ValueError):
        return None


def handoff_lines(data, prefix, tid, closed=False, digest=False):
    """Brief lines about context and continuation; the numbers stay out of the brief digest. `digest`: lines for
    the digest, where a carried request that was done still counts as shown (its removal alone sends no brief)."""
    lines = []
    live = data.get('context_live') or {}
    state = data.get('handoff_state') or {}
    log = data.get('session_log') or []
    current = live.get('session')
    if not closed and len(log) >= 2 and log[-1].get('session') == current:
        previous = log[-2]
        lines.append('CONTINUED in a fresh context (previous session peaked at %s tokens). Start from the checkpoint; '
                     'open only the files you need; do not repeat completed work.' % _k(previous.get('peak')))
    checkpoint = (data.get('checkpoints') or [None])[-1]
    if checkpoint and not closed:
        line = 'CHECKPOINT (%s · %s tokens · %s): next: %s' % (_local(checkpoint['at']), _k(checkpoint.get('tokens')),
                                                            checkpoint.get('by'), _one(checkpoint['next'], 400))
        if checkpoint.get('notes'):
            line += ' · notes: ' + _one(checkpoint['notes'], 500)
        if checkpoint.get('files'):
            line += ' · files: ' + ', '.join(f['path'] for f in checkpoint['files'][:10])
        lines.append(line)
    if state.get('session') == current and current:
        if state.get('state') in ('recommended', 'asked'):
            lines.append("CONTEXT %s tokens ≥ handoff point %s. At the next natural boundary record a checkpoint: "
                         "%s checkpoint %s --next '…' --notes '…' --now '…' --keep '…' [--shift '…'] [--file path]. A fresh "
                         "session then continues from the ledger instead of re-reading this context."
                         % (_k(live.get('tokens')), _k(state.get('limit')), prefix, tid))
        elif retry_ready(state):
            lines.append('HANDOFF READY, but automatic attempt %d of %d did not take effect. Orbit tries again when this '
                         "session next stops with work left, or at the user's next request: finish the step at hand and "
                         'end the turn. The user may also type /clear.' % (attempts(state), RETRY_LIMIT))
        elif state.get('state') == 'auto_failed':
            lines.append('HANDOFF READY, but the automatic /clear did not take effect (%d attempts): ask the user to type '
                         '/clear; the request they made is carried over to the fresh session.' % attempts(state))
        elif state.get('state') in ('checkpointed', 'told'):
            lines.append('HANDOFF READY: checkpoint saved. Orbit cannot clear this session itself, so keep working on the '
                         'next item (do not end the turn to wait): the next automatic compaction closes the handoff, '
                         'or the user types /clear (Claude Code) or /new (Codex) and the fresh session takes this task over.')
    carried = data.get('carried_prompt') or {}
    if carried.get('consumed_at') and not digest:
        carried = {}                                     # the turn that did it is over (carried_turn)
    if carried.get('text') and not closed and current and current != carried.get('from_session') \
            and carried.get('served_to') in (None, current) and carried.get('ceiling'):
        lines.append('CARRIED OVER (the message the user sent just before this fresh context, past the handoff ceiling; '
                     'it may refer to the previous answer - both follow in full after this brief; answer or do it now): '
                     + _one(carried['text'], 1200))
    elif carried.get('text') and not closed and current and current != carried.get('from_session') \
            and carried.get('served_to') in (None, current):
        lines.append('CARRIED OVER (the request the user made just before this fresh context; do it now): '
                     + _one(carried['text'], 1200))
    elif carried.get('text') and not closed and held_back(data, current) and carried.get('served_to') in (None, current):
        lines.append('HELD REQUEST (Orbit held it at %s for a fresh context that did not start; the user did not '
                     'retype it: do it here, now): ' % _local(carried.get('at')) + _one(carried['text'], 1200))
    return lines


def resume_carried(store, task, session, host, terminal=None, spawn=None):
    """A fresh session took the task over after the automatic /clear had failed (the user cleared by hand, or a
    /clear queued in the host ran later). No typist waits for it any more, so it would sit at an empty input line
    with the request in its brief (2026-11-05 11:01: ten minutes, until the user asked what happened). Type the
    carry line once, when its input line is empty. Returns the spawned pid, or None."""
    data = task['data']
    state = data.get('handoff_state') or {}
    carried = data.get('carried_prompt') or {}
    if host != 'claude' or handoff_mode(store) != 'auto' or task['status'] in ('verified', 'stalled', 'interrupted', 'closed'):
        return None
    if state.get('state') != 'adopted' or state.get('adopted_by') != session or state.get('adopted_from') != 'auto_failed':
        return None
    if not carried.get('text') or carried.get('served_to') not in (None, session) or carried.get('carry_typed_for'):
        return None
    from . import typist
    terminal = typist.detect() if terminal is None else terminal
    if not terminal:
        return None
    try:
        with store.lock('task:' + task['id']):
            current = store.get(task['id'])
            row = current['data'].get('carried_prompt') or {}
            if row.get('at') != carried.get('at') or row.get('carry_typed_for'):
                return None
            row['carry_typed_for'] = session              # once: a second SessionStart must not type it again
            store.save(current, current['status'], 'carry_line_scheduled', {'session': session, 'layer': 'context'})
    except (RuntimeError, ValueError):
        return None
    return (spawn or typist.spawn)(terminal, typist.carry_steps(), store.home / 'hooks.log', home=store.home, task=task['id'])


def context_view(data):
    live = data.get('context_live') or {}
    return {'tokens': live.get('tokens'), 'start': live.get('start'), 'peak': live.get('peak'),
            'limit': live.get('limit'), 'threshold': live.get('threshold'), 'threshold_source': live.get('threshold_source'),
            'session': live.get('session'), 'at': live.get('at'), 'model': live.get('model'), 'window': live.get('window')}


def _k(value):
    if not isinstance(value, (int, float)) or not value:
        return '?'
    return '%dk' % round(value / 1000)


def _one(text, limit):
    return re.sub(r'\s+', ' ', str(text or '')).strip()[:limit]


def _local(stamp):
    import datetime
    try:
        return datetime.datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).astimezone().strftime('%H:%M')
    except (ValueError, TypeError):
        return str(stamp or '')[:16]


# ---------------------------------------------------------------- unattended sessions

def rollover_due(store, task, key):
    """True when the owned executor session should restart from a ledger handoff before the next turn."""
    data = task['data']
    options = data.get('options') or {}
    if options.get('auto_handoff') is False:
        return False
    threshold = options.get('context_budget')
    if threshold is None:
        source = (data.get('development') or {}).get('source', task['workspace'])
        threshold, _ = resolve_threshold(store, source, task.get('provider'))
    measurement = (data.get('context_measurements') or {}).get(key, {})
    tokens = measurement.get('tokens')
    threshold = host_cap(threshold, task.get('provider'), measurement.get('window'))
    if not threshold or not isinstance(tokens, int) or not data.get('sessions', {}).get(key):
        return False
    start = (data.get('context_start') or {}).get(key)
    return tokens >= limit_for_session(threshold, start)
