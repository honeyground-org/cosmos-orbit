"""A session whose tools are all refused: Orbit stops sending it back to work, and says so once.

Measured 2026-11-30 (Claude Code 2.1.332): a settings change pointed every open session at a local proxy, and Claude
Code withdrew Code Mode from the sessions that had started with it ("Nothing ran. Code Mode (experimental) is no
longer allowed in this session: it isn't offered yet through a gateway or proxy … Start a new session to continue.").
A Code Mode session has one tool, the script runner, so nothing could run there any more. Orbit's Stop guard did not
know that: it asked again for the result goals to be revised, then to continue, and the session answered with the
same refused call — 11 refusals in a row, and the user was told twice that it could not run the command.

So the last tool results of the session's transcript are read: when they are this host refusal and no tool has run
since, the session is blocked. A blocked session is not sent back by the Stop guard, its supervisor or the patrol;
the Stop gives one message (per blocked spell) with the way out, and the next tool that runs ends the spell.
"""
import json
import re

# The host's words for "this session can no longer run any tool". Add a pattern only for a refusal that holds for the
# rest of the session; a refusal of one call (a permission denied, a hook) is not a blocked session.
REFUSALS = (
    re.compile(r'Nothing ran\. Code Mode \(experimental\) is no longer allowed in this session'),
    re.compile(r'is no longer allowed in this session[^\n]{0,400}Start a new session to continue'),
)
KEY = 'blocked-told:'


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return ' '.join(part.get('text', '') for part in content if isinstance(part, dict))
    return ''


def refused(text):
    return any(pattern.search(text or '') for pattern in REFUSALS)


def tools_blocked(path):
    """{'since', 'last', 'count', 'text'} when the session's latest tool results are all the host refusing to run
    anything, else None."""
    from .routes import _tail
    count, since, last, text = 0, None, None, ''
    for line in reversed(_tail(path)):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get('isSidechain') or row.get('type') != 'user':
            continue
        content = (row.get('message') or {}).get('content')
        results = [part for part in content or () if isinstance(part, dict) and part.get('type') == 'tool_result'] \
            if isinstance(content, list) else []
        if not results:
            continue
        for part in reversed(results):
            words = _text(part.get('content'))
            if not refused(words):
                return _found(count, since, last, text)
            count += 1
            since = row.get('timestamp') or since
            last = last or row.get('timestamp')
            text = text or words
    return _found(count, since, last, text)


def _found(count, since, last, text):
    if not count:
        return None
    return {'count': count, 'since': since, 'last': last, 'text': text[:300]}


def session_blocked(store, session):
    from .verifier import TRANSCRIPT_KEY
    path = store.preference(TRANSCRIPT_KEY + session) if session else None
    return tools_blocked(path) if path else None


def stop_notice(store, session, found):
    """The Stop's reply for a blocked session: one message per blocked spell, then nothing."""
    if store.preference(KEY + (session or '')) == found['since']:
        return None
    store.preference(KEY + (session or ''), found['since'] or '')
    from .attach import orbit_command
    orbit = orbit_command(store)
    reason = re.sub(r'^Nothing ran\.\s*', '', found['text']).strip()
    return {'systemMessage': (
        'Orbit: this session can no longer run any tool (%d refused in a row: "%s"). Orbit will not send it back to '
        'work, since every call would be refused the same way. Continue in a new session in this pane with this '
        'conversation carried over: type "코드모드 꺼줘" (turn off code mode) here, or quit and run `%s route run '
        'claude --carry`. When the cause is gone (for Code Mode: no gateway or proxy in ANTHROPIC_BASE_URL), a new '
        'session has Code Mode again.' % (found['count'], reason[:200], orbit))}
