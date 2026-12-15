"""Lean: a large output from an external source stays outside the conversation.

Why. Every tool result a session receives is re-read on every later request until the context is compacted or handed
off. A browser snapshot, a GitHub API reply or an MCP search result is often 20-200 KB of which the session needs a few
lines. context-mode (github.com/mksglu/context-mode, ELv2; no code taken from it, only the measured idea) showed both
sides of this: on outputs of 10 KB and more, 98-99% of the bytes never needed to reach the model, while on small tasks
the plugin cost about 6% more tokens (fixed tool schemas) and on some large tasks the model spent extra turns fetching
what had been held back. Reading source code, debugging and log reading gained little: there the model needs the
exact lines.

So Lean touches only output that comes from outside the machine's code: MCP tools (browser snapshots, connectors,
search), WebFetch and shell commands whose last stage talks to the network (curl, gh, aws, kubectl, ...). Read, Grep,
Edit and ordinary shell commands are never touched. It adds no tool to the session (no schema cost): the way back to
the full text is a shell command, cosmos-orbit lean show|search. Nothing is lost: the whole output is kept in a local
SQLite index (<home>/lean/lean.db) and comes back verbatim on request.

Hosts (checked against the binaries on 2026-12-15). Claude Code 2.1.347: a PostToolUse hook's updatedToolOutput
replaces the output before the model sees it, if it keeps the tool's own output shape (otherwise the host keeps the
original). Codex 0.177.4: PostToolUse takes updatedMCPToolOutput only, so Lean replaces MCP output there; Codex already
cuts long shell output itself. Inside Claude Code's Code Mode (and a call nested in Codex's exec) a script receives
the tool's output and prints only what it chooses: replacing it would break the script, so Lean stays out there.

Settings, winner first: this session -> ORBIT_LEAN (mode only) -> <home>/settings.json section "lean" -> built in
(off, 6k). Modes: off, measure (record what it would have done, change nothing), on.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

MODES = ('off', 'measure', 'on')
ALIASES = {'true': 'on', 'yes': 'on', '1': 'on', 'false': 'off', 'no': 'off', '0': 'off'}
BUILT_IN = {'mode': 'off', 'at': 6000, 'digest': 2400}
ENV = 'ORBIT_LEAN'
SECTION = 'lean'
SESSION_TABLE = 'lean_sessions'
DIR = 'lean'
DB_NAME = 'lean.db'
KEEP_OUTPUTS = 500            # outputs kept whole (newest first)
KEEP_DAYS = 30
KEEP_RAW_BYTES = 300_000_000  # and no more than this much raw text in all
MAX_RAW = 50_000_000          # one output larger than this is kept up to here
AT_MIN, AT_MAX = 2000, 2_000_000
DIGEST_MIN, DIGEST_MAX = 800, 12000
CHUNK_CHARS = 1200
SHOW_CHARS = 12000
SEARCH_SNIPPET = 800
STDERR_KEEP = 1000
HOSTS = ('claude', 'codex')
# Tools that are local reading, not outside data: the memory a session asked for, a code index's snippet.
SKIP_BUILT_IN = (r'^mcp__brain__', r'^mcp__codebase-memory-mcp__')
# The last stage of a shell command talks to the network when its command word is one of these.
NET_WORDS = frozenset(('curl', 'wget', 'http', 'https', 'xh', 'httpie', 'aws', 'gcloud', 'gsutil', 'bq', 'az',
                       'kubectl', 'vercel', 'netlify', 'stripe', 'firebase', 'doctl', 'flyctl', 'fly', 'heroku', 'gh',
                       'glab', 'hub'))
GH_LOCAL = frozenset(('auth', 'config', 'alias', 'extension', 'completion', 'help', 'version', '--version', '--help'))
WRAPPERS = frozenset(('sudo', 'env', 'time', 'nice', 'nohup', 'command', 'exec', 'xargs', 'timeout', 'caffeinate',
                      'gtimeout', 'stdbuf'))
SEGMENTS = re.compile(r'\n|;|&&|\|\|')
ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
CODE_MODE_ENV = 'CLAUDE_CODE_EXPERIMENTAL_CODE_MODE'
WORD = re.compile(r'[^\W_]+', re.UNICODE)
STOP = frozenset('a an and are as at be by for from has have in is it its of on or that the this to was were will '
                 'with you your me my we our i do does please can could would should what which how why'.split())


# ---------------------------------------------------------------- what Lean looks at

def _basename(word):
    return word.rsplit('/', 1)[-1].strip('"\'')


def network_word(command, patterns=()):
    """The network command word of a shell command's last stage ('curl', 'gh', ... or 'pattern'), or None.

    Only the last stage decides: 'curl -o f URL && python3 parse.py f' prints what parse.py prints, which the session
    asked for, while 'cd x && curl URL | jq .' prints the API's data."""
    if not isinstance(command, str) or not command.strip():
        return None
    text = command[:20000]
    for pattern in patterns:
        try:
            if re.search(pattern, text):
                return 'pattern'
        except (re.error, TypeError):
            continue
    segments = [part for part in SEGMENTS.split(text) if part.strip()]
    if not segments:
        return None
    for stage in segments[-1].split('|'):
        words = stage.strip().split()
        i = 0
        while i < len(words):
            word = words[i]
            if ASSIGNMENT.match(word) or word in ('(', '{', '!', 'then', 'do'):
                i += 1
                continue
            if _basename(word) in WRAPPERS:
                i += 1
                while i < len(words) and (words[i].startswith('-') or re.match(r'^\d+[smhd]?$', words[i])):
                    i += 1
                continue
            break
        if i >= len(words):
            continue
        word = _basename(words[i])
        if word not in NET_WORDS:
            continue
        if word == 'gh' and (i + 1 >= len(words) or words[i + 1] in GH_LOCAL):
            continue
        return word
    return None


def _skipped(tool, skip):
    for pattern in tuple(SKIP_BUILT_IN) + tuple(skip or ()):
        try:
            if re.search(pattern, tool):
                return True
        except (re.error, TypeError):
            continue
    return False


def category(tool, tool_input, skip=(), patterns=()):
    """('mcp' | 'web' | 'net', label) for an external source Lean may shorten, else (None, why not)."""
    tool = tool or ''
    if tool.startswith('mcp__'):
        if _skipped(tool, skip):
            return None, 'skipped tool'
        return 'mcp', tool
    if tool == 'WebFetch':
        return 'web', tool
    if tool == 'Bash':
        command = (tool_input or {}).get('command') if isinstance(tool_input, dict) else None
        if isinstance(command, list):
            command = ' '.join(str(part) for part in command)
        word = network_word(command, patterns)
        if word:
            return 'net', 'Bash:' + word
        return None, 'local shell'
    return None, 'not an outside source'


# ---------------------------------------------------------------- settings

def mode_value(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    value = ALIASES.get(value, value)
    return value if value in MODES else None


def size_value(value, low=AT_MIN, high=AT_MAX):
    """A byte or character count from 6000, '6k', '6kb', '1.5m'; None when unreadable or out of range."""
    if value is None or isinstance(value, (bool, list, dict)):
        return None
    match = re.match(r'^\s*(\d+(?:\.\d+)?)\s*([km]?)b?\s*$', str(value).lower())
    if not match:
        return None
    number = float(match.group(1)) * {'': 1, 'k': 1000, 'm': 1_000_000}[match.group(2)]
    number = int(number)
    return number if low <= number <= high else None


def _file_settings(home):
    try:
        data = json.loads((Path(home) / 'settings.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _section(data):
    section = (data or {}).get(SECTION)
    return section if isinstance(section, dict) else {}


def _list(section, key):
    value = section.get(key)
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def effective(store, session=None, environ=None, data=None):
    """Mode, trigger size and digest budget that apply here, each with where it came from."""
    from .offload import session_override
    env = os.environ if environ is None else environ
    if data is None:
        data = _file_settings(store.home)
    section = _section(data)
    override = session_override(store, session, SESSION_TABLE) if session else {}
    result = {}
    candidates = [(mode_value(override.get('mode')), 'session'), (mode_value(env.get(ENV) or ''), 'environment'),
                  (mode_value(section.get('mode')), 'global'), (BUILT_IN['mode'], 'built-in')]
    result['mode'], result['mode_source'] = next((v, s) for v, s in candidates if v is not None)
    candidates = [(size_value(override.get('at')), 'session'), (size_value(section.get('at')), 'global'),
                  (BUILT_IN['at'], 'built-in')]
    result['at'], result['at_source'] = next((v, s) for v, s in candidates if v is not None)
    candidates = [(size_value(override.get('digest'), DIGEST_MIN, DIGEST_MAX), 'session'),
                  (size_value(section.get('digest'), DIGEST_MIN, DIGEST_MAX), 'global'), (BUILT_IN['digest'], 'built-in')]
    result['digest'], result['digest_source'] = next((v, s) for v, s in candidates if v is not None)
    result['skip'] = _list(section, 'skip')
    result['patterns'] = _list(section, 'patterns')
    return result


def configure(store, scope, session=None, mode=None, at=None, digest=None, reset=False):
    from .offload import session_override, _write_session
    changed = {'scope': scope}
    if mode is not None:
        value = mode_value(mode)
        if value is None:
            raise ValueError('The lean mode is on, off or measure')
        changed['mode'] = value
    if at is not None:
        value = size_value(at)
        if value is None:
            raise ValueError('Give the size from which Lean shortens an output, such as 6k (between 2k and 2m)')
        changed['at'] = value
    if digest is not None:
        value = size_value(digest, DIGEST_MIN, DIGEST_MAX)
        if value is None:
            raise ValueError('Give the size of what reaches the conversation, such as 2400 (between 800 and 12000)')
        changed['digest'] = value

    def apply(section):
        if reset:
            for key in ('mode', 'at', 'digest'):
                section.pop(key, None)
        for key in ('mode', 'at', 'digest'):
            if key in changed:
                section[key] = changed[key]

    if scope == 'global':
        from .continuity import settings_path, update_settings
        update_settings(store, apply, SECTION)
        changed['settings_file'] = str(settings_path(store))
    else:
        if not session:
            raise ValueError('No session here; add --global, or --session ID')
        data = dict(session_override(store, session, SESSION_TABLE))
        apply(data)
        _write_session(store, session, data, SESSION_TABLE)
        changed['session'] = session
    if reset:
        changed['reset'] = True
    return changed


# ---------------------------------------------------------------- the index

def db_path(home):
    return Path(home) / DIR / DB_NAME


SCHEMA = '''
  CREATE TABLE IF NOT EXISTS outputs (ref TEXT PRIMARY KEY, at TEXT NOT NULL, session TEXT, host TEXT, tool TEXT,
    category TEXT, cwd TEXT, mode TEXT, bytes INTEGER NOT NULL, delivered INTEGER NOT NULL, pieces INTEGER,
    intent TEXT, raw TEXT);
  CREATE INDEX IF NOT EXISTS outputs_at ON outputs(at);
  CREATE TABLE IF NOT EXISTS reads (at TEXT NOT NULL, ref TEXT, how TEXT, bytes INTEGER);
'''


def connect(home):
    """The index, created on first use. Several hooks can open it at once (parallel tool calls, two sessions): the
    journal mode is set only when it is not WAL yet, and a lock met while opening is waited out, not raised (two
    Codex calls 0.3 s apart met 'database is locked' here on 2026-12-15)."""
    path = db_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=5)
    for attempt in range(6):
        try:
            db.execute('PRAGMA busy_timeout=5000')
            if str(db.execute('PRAGMA journal_mode').fetchone()[0]).lower() != 'wal':
                db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
            try:
                db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(ref UNINDEXED, ord UNINDEXED, title, "
                           "body, tokenize='porter unicode61')")
            except sqlite3.OperationalError as error:   # an SQLite without FTS5: search falls back to LIKE
                if 'locked' in str(error):
                    raise
                db.execute('CREATE TABLE IF NOT EXISTS chunks (ref TEXT, ord INTEGER, title TEXT, body TEXT)')
            return db
        except sqlite3.OperationalError as error:
            if 'locked' not in str(error) or attempt == 5:
                db.close()
                raise
            time.sleep(0.05 * (attempt + 1))
    return db


def _fts(db):
    row = db.execute("SELECT sql FROM sqlite_master WHERE name='chunks'").fetchone()
    return bool(row and 'fts5' in (row[0] or '').lower())


def _now():
    from .store import now
    return now()


def _prune(db):
    cutoff = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(time.time() - KEEP_DAYS * 86400))
    old = [r[0] for r in db.execute('SELECT ref FROM outputs WHERE at<? OR ref NOT IN '
                                    '(SELECT ref FROM outputs ORDER BY at DESC LIMIT ?)', (cutoff, KEEP_OUTPUTS))]
    total = 0
    for ref, size in db.execute('SELECT ref, length(raw) FROM outputs WHERE raw IS NOT NULL ORDER BY at DESC'):
        total += size or 0
        if total > KEEP_RAW_BYTES:
            old.append(ref)
    for ref in set(old):
        db.execute('DELETE FROM chunks WHERE ref=?', (ref,))
        db.execute('DELETE FROM outputs WHERE ref=?', (ref,))


def new_ref(*parts):
    seed = '\0'.join(str(p) for p in parts) + '\0' + repr(time.time()) + '\0' + str(os.getpid())
    return 'L' + hashlib.sha1(seed.encode('utf-8', 'replace')).hexdigest()[:7]


def keep(home, ref, text, chunks, meta, mode):
    """Write one output and its chunks. In measure mode only the sizes are kept."""
    db = connect(home)
    try:
        with db:
            db.execute('INSERT OR REPLACE INTO outputs (ref, at, session, host, tool, category, cwd, mode, bytes, '
                       'delivered, pieces, intent, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (ref, _now(), meta.get('session'), meta.get('host'), meta.get('tool'), meta.get('category'),
                        meta.get('cwd'), mode, meta['bytes'], meta['delivered'], len(chunks),
                        (meta.get('intent') or '')[:500], text if mode == 'on' else None))
            if mode == 'on':
                db.executemany('INSERT INTO chunks (ref, ord, title, body) VALUES (?,?,?,?)',
                               [(ref, i, c['title'], c['body']) for i, c in enumerate(chunks)])
            _prune(db)
    finally:
        db.close()


# ---------------------------------------------------------------- reading an output

def _json(text):
    stripped = text.lstrip()
    if not stripped or stripped[0] not in '[{':
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


HTML = re.compile(r'^\s*(<!doctype html|<html\b)', re.I)


def html_text(text):
    text = re.sub(r'(?is)<(script|style|noscript)\b.*?</\1>', ' ', text)
    text = re.sub(r'(?i)<br\s*/?>|</(p|div|li|tr|h[1-6]|section|article|header|footer)>', '\n', text)
    text = re.sub(r'<[^>]+>', ' ', text)
    for entity, char in (('&nbsp;', ' '), ('&amp;', '&'), ('&lt;', '<'), ('&gt;', '>'), ('&quot;', '"'), ('&#39;', "'")):
        text = text.replace(entity, char)
    lines = [re.sub(r'[ \t]+', ' ', line).strip() for line in text.splitlines()]
    return '\n'.join(line for line in lines if line)


def _compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str)


def _main_list(data, path=''):
    """The largest list within two levels of a JSON value: (path, list), or (None, None)."""
    best = (None, None)
    if isinstance(data, list):
        return path or '$', data
    if isinstance(data, dict):
        for key, value in data.items():
            here = (path + '.' if path else '') + str(key)
            if isinstance(value, list) and (best[1] is None or len(value) > len(best[1])):
                best = (here, value)
            elif isinstance(value, dict):
                for key2, value2 in value.items():
                    if isinstance(value2, list) and (best[1] is None or len(value2) > len(best[1])):
                        best = (here + '.' + str(key2), value2)
    return best


def _brief(value, depth=0):
    """A JSON value with long strings and lists shortened, to show what an item looks like."""
    if isinstance(value, str):
        return value if len(value) <= 80 else value[:60] + '... (%d chars)' % len(value)
    if isinstance(value, list):
        head = [_brief(v, depth + 1) for v in value[:3]]
        return head + (['... %d more' % (len(value) - 3)] if len(value) > 3 else [])
    if isinstance(value, dict):
        if depth > 2:
            return '{%d keys}' % len(value)
        return {k: _brief(v, depth + 1) for k, v in list(value.items())[:16]}
    return value


SHORT_KEYS = ('id', 'number', 'key', 'name', 'title', 'state', 'status', 'type', 'url', 'html_url', 'login', 'ref',
              'role', 'label', 'text', 'value', 'date', 'created_at', 'updated_at')


def index_lines(items, limit):
    """One line per item of a list of objects, its short scalar fields only (ids, names, titles, states)."""
    lines, used = [], 0
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            return []
        fields = []
        keys = [k for k in SHORT_KEYS if k in item] + [k for k in item if k not in SHORT_KEYS]
        for key in keys:
            value = item[key]
            if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
                fields.append('%s=%s' % (key, _compact(value)))
            elif isinstance(value, str) and len(value) <= 90 and '\n' not in value:
                fields.append('%s=%s' % (key, value))
            if len(fields) >= 5:
                break
        line = '[%d] %s' % (i, ' · '.join(fields))[:200]
        if used + len(line) + 1 > limit:
            lines.append('... %d more items' % (len(items) - i))
            break
        lines.append(line)
        used += len(line) + 1
    return lines


def _type(value):
    if isinstance(value, dict):
        return '{%d keys}' % len(value)
    if isinstance(value, list):
        return 'list[%d]' % len(value)
    if isinstance(value, str):
        return repr(value) if len(value) <= 32 else 'str(%d)' % len(value)
    return _compact(value)


def json_chunks(data):
    """Whole items of the main list (or top-level keys), joined up to CHUNK_CHARS; titles carry the JSON path."""
    path, items = _main_list(data)
    chunks = []
    if items is not None and len(items) >= 3:
        prefix = '' if path == '$' else path
        current, first = [], 0
        for i, item in enumerate(items):
            piece = _compact(item)
            if current and sum(len(p) + 1 for p in current) + len(piece) > CHUNK_CHARS:
                chunks.append({'title': '%s[%d..%d]' % (prefix, first, i - 1), 'body': '\n'.join(current)})
                current, first = [], i
            current.append(piece)
        if current:
            chunks.append({'title': '%s[%d..%d]' % (prefix, first, len(items) - 1), 'body': '\n'.join(current)})
        if isinstance(data, dict):
            top = (path or '').split('.')[0]
            rest = {k: v for k, v in data.items() if str(k) != top}
            if rest:
                chunks.insert(0, {'title': '(other keys)', 'body': _compact(rest)[:CHUNK_CHARS * 4]})
        return chunks
    if isinstance(data, dict):
        for key, value in data.items():
            chunks.append({'title': str(key), 'body': _compact({key: value})})
        return chunks
    return text_chunks(_compact(data))


def text_chunks(text):
    """Line runs of up to CHUNK_CHARS; a Markdown heading starts a new chunk and names it."""
    chunks, current, size, start, heading = [], [], 0, 1, ''
    lines = text.splitlines() or [text]
    for number, line in enumerate(lines, 1):
        is_heading = bool(re.match(r'^#{1,4} ', line))
        if current and (size + len(line) + 1 > CHUNK_CHARS or is_heading):
            chunks.append({'title': '%slines %d-%d' % ((heading + ' · ') if heading else '', start, number - 1),
                           'body': '\n'.join(current)})
            current, size, start = [], 0, number
        if is_heading:
            heading = line.strip('# ').strip()[:60]
        while len(line) > CHUNK_CHARS * 2:   # one minified line: cut it into pieces of its own
            chunks.append({'title': 'line %d (part)' % number, 'body': line[:CHUNK_CHARS]})
            line = line[CHUNK_CHARS:]
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append({'title': '%slines %d-%d' % ((heading + ' · ') if heading else '', start, len(lines)),
                       'body': '\n'.join(current)})
    return chunks


def shape(text, data=None):
    """A few lines that tell the session what kind of output this is and how it is built."""
    if data is not None:
        lines = []
        if isinstance(data, dict):
            keys = list(data.items())[:24]
            lines.append('JSON object: ' + ', '.join('%s: %s' % (k, _type(v)) for k, v in keys)
                         + (', ...' if len(data) > 24 else ''))
        path, items = _main_list(data)
        if items is not None:
            counts = {}
            for item in items[:50]:
                if isinstance(item, dict):
                    for key in item:
                        counts[key] = counts.get(key, 0) + 1
            where = 'top level' if path == '$' else path
            if counts:
                keys = sorted(counts, key=lambda k: -counts[k])[:20]
                lines.append('%s: list of %d; item keys: %s' % (where, len(items), ', '.join(keys)))
            else:
                lines.append('%s: list of %d' % (where, len(items)))
            if items:
                lines.append('first item: ' + _compact(_brief(items[0]))[:360])
        return '\n'.join(lines)
    lines = text.splitlines()
    head = [line[:200] for line in lines[:8]]
    return 'Text, %d lines. First lines:\n%s' % (len(lines), '\n'.join('  ' + line for line in head))


def _stem(word):
    if len(word) > 4 and word.endswith('ies'):
        return word[:-3] + 'y'
    if len(word) > 3 and word.endswith('s') and not word.endswith('ss'):
        return word[:-1]
    return word


def words(text):
    return [_stem(w.lower()) for w in WORD.findall(text or '') if len(w) > 1 and w.lower() not in STOP]


def rank(chunks, query):
    """BM25 over this output's chunks; (index, score) best first, only chunks that share a word with the query."""
    terms = list(dict.fromkeys(words(query)))[:40]
    if not terms or not chunks:
        return []
    docs = [words(c['title'] + ' ' + c['body']) for c in chunks]
    n = len(docs)
    average = (sum(len(d) for d in docs) / n) or 1.0
    frequency = {t: sum(1 for d in docs if t in d) for t in terms}
    if n >= 4:
        # A word in most chunks ('issue' in a list of issues) tells them apart from nothing: it does not rank.
        frequency = {t: f for t, f in frequency.items() if f <= n * 0.6}
    scored = []
    for i, doc in enumerate(docs):
        counts = {}
        for w in doc:
            if w in frequency:
                counts[w] = counts.get(w, 0) + 1
        if not counts:
            continue
        score = 0.0
        for term, tf in counts.items():
            idf = math.log(1 + (n - frequency[term] + 0.5) / (frequency[term] + 0.5))
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(doc) / average))
        scored.append((i, score))
    scored.sort(key=lambda pair: -pair[1])
    return scored


def around(body, intent, size):
    """At most size characters of body, around the first place a word of the call occurs (its head when none does).

    A matched chunk is ranked by words anywhere in it, so its head alone can miss the very line that matched (a JSON
    item whose long body ends with the answer). The word that occurs least often in the body is taken: the rarest is
    the one the call is about, 'issue' in a list of issues is not."""
    if len(body) <= size:
        return body
    lower = body.lower()
    best = None
    for term in set(w.lower() for w in WORD.findall(intent or '') if len(w) > 2 and w.lower() not in STOP):
        count = lower.count(term)
        if count and (best is None or (count, -len(term)) < (best[0], -len(best[1]))):
            best = (count, term)
    if best is None:
        return body[:size].rsplit('\n', 1)[0] if '\n' in body[:size] else body[:size]
    at = lower.find(best[1])
    start = max(0, min(at - size // 3, len(body) - size))
    end = start + size
    return ('... ' if start else '') + body[start:end] + (' ...' if end < len(body) else '')


def build(text, intent, ref, tool, budget, command='cosmos-orbit'):
    """(digest, chunks): what reaches the conversation instead of the output, and the chunks to keep."""
    data = _json(text)
    readable = html_text(text) if data is None and HTML.match(text[:500]) else text
    chunks = json_chunks(data) if data is not None else text_chunks(readable)
    size = len(text.encode('utf-8', 'replace'))
    head = ('[Orbit lean] %s returned %s bytes (%s lines). The whole output is kept outside this conversation as %s; '
            'below are its shape and the parts that match this call.' % (tool, format(size, ','),
                                                                         format(text.count('\n') + 1, ','), ref))
    tail = ('The parts above are verbatim; read more only when they lack what you need: %s lean show %s '
            "[--grep RE | --lines A-B | --json PATH | --chunk N] · %s lean search 'words' --ref %s" % (command, ref,
                                                                                                     command, ref))
    room = budget - len(head) - len(tail) - 4
    sketch = shape(readable, data)
    if len(sketch) > int(room * 0.45):
        sketch = sketch[:int(room * 0.45)].rsplit('\n', 1)[0] + '\n  ...'
    parts = [head, 'Shape: ' + sketch]
    room -= len(sketch) + 8
    ranked = rank(chunks, intent)
    path, items = _main_list(data) if data is not None else (None, None)
    if items and len(items) >= 3 and room > 300:
        share = 0.5 if ranked else 0.9
        lines = index_lines(items, int(room * share))
        if lines:
            where = '' if path == '$' else ' of ' + path
            block = 'Index%s (short fields of each item; whole items: lean show %s --json PATH):\n%s' % (
                where, ref, '\n'.join(lines))
            parts.append(block)
            room -= len(block) + 1
            if not ranked:
                ranked = []
    shown = []
    if room > 120:
        picks = [i for i, _ in ranked] or ([] if data is None or items else [0])
        if data is None and not ranked and len(chunks) > 1:
            picks = [len(chunks) - 1]             # nothing matched: the end of a text output (a summary, a total)
        for i in picks:
            chunk = chunks[i]
            label = '[chunk %d · %s]' % (i, chunk['title'])
            body = chunk['body']
            if len(label) + len(body) + 2 > room:
                if shown or room < 200:
                    break
                body = around(body, intent, max(0, room - len(label) - 60)) + \
                    '\n  ... (the whole chunk: lean show %s --chunk %d)' % (ref, i)
            shown.append(label + '\n' + body)
            room -= len(label) + len(body) + 2
            if room < 150:
                break
    if shown:
        top = set(words(chunks[ranked[0][0]]['title'] + ' ' + chunks[ranked[0][0]]['body'])) if ranked else set()
        matched = [w for w in dict.fromkeys(words(intent)) if w in top]
        why = (', matched on: ' + ', '.join(matched[:8])) if ranked and matched else ''
        parts.append('Parts (%d of %d chunks%s):' % (len(shown), len(chunks), why))
        parts.extend(shown)
    else:
        parts.append('(%d chunks; none matched this call: search or show to read them)' % len(chunks))
    parts.append(tail)
    return '\n'.join(parts), chunks


# ---------------------------------------------------------------- the hook

def _mcp_text(value):
    """The text of an MCP result and whether Lean may replace it (no images or other non-text blocks)."""
    if isinstance(value, str):
        return value, True
    blocks = value.get('content') if isinstance(value, dict) else value
    if isinstance(blocks, list):
        texts = []
        for block in blocks:
            if isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str):
                texts.append(block['text'])
            elif isinstance(block, str):
                texts.append(block)
            else:
                return None, False
        return '\n'.join(texts), True
    if isinstance(value, dict):
        return _compact(value), False
    return None, False


def response_text(tool, response):
    """(text, replaceable) of a tool's response as the host hands it to PostToolUse."""
    if tool == 'Bash' and isinstance(response, dict):
        if response.get('isImage') or response.get('interrupted'):
            return None, False
        stdout = response.get('stdout') if isinstance(response.get('stdout'), str) else ''
        persisted = response.get('persistedOutputPath')
        if isinstance(persisted, str) and persisted:
            try:
                with open(persisted, 'r', encoding='utf-8', errors='replace') as handle:
                    stdout = handle.read(MAX_RAW)
            except OSError:
                pass
        stderr = response.get('stderr') if isinstance(response.get('stderr'), str) else ''
        return stdout + (('\n[stderr]\n' + stderr) if stderr else ''), True
    if tool == 'WebFetch' and isinstance(response, dict):
        result = response.get('result')
        return (result, True) if isinstance(result, str) else (None, False)
    if tool.startswith('mcp__'):
        if isinstance(response, dict) and response.get('isError'):
            return None, False
        return _mcp_text(response)
    return None, False


def replacement(tool, response, digest):
    """The response with the digest in place of its text, in the tool's own shape (the host checks the shape)."""
    if tool == 'Bash':
        out = {k: v for k, v in response.items() if k not in ('persistedOutputPath', 'persistedOutputSize')}
        stderr = response.get('stderr') if isinstance(response.get('stderr'), str) else ''
        out.update(stdout=digest, stderr=stderr if len(stderr) <= STDERR_KEEP else '', interrupted=False)
        return out
    if tool == 'WebFetch':
        return dict(response, result=digest)
    if isinstance(response, str):
        return digest
    if isinstance(response, list):
        return [{'type': 'text', 'text': digest}]
    if isinstance(response, dict) and isinstance(response.get('content'), list):
        out = {k: v for k, v in response.items() if k != 'structuredContent'}
        out['content'] = [{'type': 'text', 'text': digest}]
        return out
    return None


def last_prompt(transcript, limit=262144):
    """The last thing the user typed, from the tail of a Claude Code or Codex transcript ('' when none)."""
    if not transcript:
        return ''
    try:
        with open(transcript, 'rb') as handle:
            handle.seek(0, 2)
            end = handle.tell()
            handle.seek(max(0, end - limit))
            tail = handle.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return ''
    for line in reversed(tail):
        if '"user' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get('type') == 'user' and not row.get('isMeta'):        # Claude Code
            content = (row.get('message') or {}).get('content')
            if isinstance(content, str) and content.strip():
                return content[:2000]
            if isinstance(content, list):
                texts = [b.get('text', '') for b in content if isinstance(b, dict) and b.get('type') == 'text']
                if texts and not any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in content):
                    return ' '.join(texts)[:2000]
        payload = row.get('payload') or {}
        if payload.get('type') == 'user_message' and isinstance(payload.get('message'), str):   # Codex
            return payload['message'][:2000]
        if payload.get('type') == 'message' and payload.get('role') == 'user':
            texts = [b.get('text', '') for b in payload.get('content') or [] if isinstance(b, dict)]
            text = ' '.join(t for t in texts if t and not t.startswith('<'))
            if text.strip():
                return text[:2000]
    return ''


def _strings(value, out, depth=0):
    if depth > 4 or len(out) > 60:
        return out
    if isinstance(value, str):
        out.append(value[:400])
    elif isinstance(value, dict):
        for item in value.values():
            _strings(item, out, depth + 1)
    elif isinstance(value, list):
        for item in value[:20]:
            _strings(item, out, depth + 1)
    return out


def _off_here(env):
    for name in ('ORBIT', 'COSMOS_ORBIT'):
        if (env.get(name) or '').strip().lower() in ('off', '0', 'false', 'no'):
            return True
    return False


def decide(home, host, payload, environ=None):
    """The hook's answer for one PostToolUse, or None. Cheapest tests first: this runs after every matched call."""
    env = os.environ if environ is None else environ
    tool = payload.get('tool_name') or ''
    response = payload.get('tool_response')
    if response is None:
        return None
    if host == 'claude' and (env.get(CODE_MODE_ENV) or '').strip().lower() in ('1', 'true', 'on', 'yes'):
        return None                                   # Code Mode: a script receives this output, not the model
    if payload.get('parent_tool_use_id'):
        return None                                   # a call nested in a script (Codex exec): the same
    if host == 'codex' and not tool.startswith('mcp__'):
        return None                                   # Codex replaces MCP output only
    if host == 'codex' and str(payload.get('tool_use_id') or '').startswith('exec-'):
        # An MCP call made inside a Codex exec script (tool_use_id 'exec-<uuid>'). Seen with codex-cli 0.177.4 on
        # 2026-12-15: every MCP call went through exec, even with code_mode off in config.toml, and the script received
        # the original output whatever the hook returned. Keeping it would cost a copy and could break the script.
        return None
    if _off_here(env):
        return None
    settings_file = _file_settings(home)
    section = _section(settings_file)
    kind, label = category(tool, payload.get('tool_input'), _list(section, 'skip'), _list(section, 'patterns'))
    if kind is None:
        return None
    text, replaceable = response_text(tool, response)
    if not text or not replaceable:
        return None
    size = len(text.encode('utf-8', 'replace'))
    if size < AT_MIN:
        return None
    from .store import Store
    store = Store(home)
    try:
        session = payload.get('session_id')
        settings = effective(store, session, env, settings_file)
        if settings['mode'] == 'off' or size < settings['at']:
            return None
        from .attach import orbit_command
        command = orbit_command(store)
    finally:
        store.close()
    intent = ' '.join(_strings(payload.get('tool_input'), [])) + ' ' + last_prompt(payload.get('transcript_path'))
    ref = new_ref(session, tool, size)
    digest, chunks = build(text[:MAX_RAW], intent, ref, label, settings['digest'], command)
    keep(home, ref, text[:MAX_RAW], chunks, {'session': session, 'host': host, 'tool': tool, 'category': kind,
                                            'cwd': payload.get('cwd'), 'bytes': size,
                                            'delivered': len(digest.encode('utf-8')), 'intent': intent},
         settings['mode'])
    if settings['mode'] != 'on':
        return None
    shaped = replacement(tool, response, digest)
    if shaped is None:
        return None
    field = 'updatedMCPToolOutput' if host == 'codex' else 'updatedToolOutput'
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', field: shaped}}


def post_tool_main(home, host, stdin=None):
    """cosmos-orbit hook post-tool: stdin carries the event, stdout one JSON object or nothing. Exit 0 always."""
    stdin = sys.stdin if stdin is None else stdin
    home = Path(home or os.environ.get('HARNESS_HOME', '~/.local/share/local-harness')).expanduser()
    try:
        raw = stdin.read(MAX_RAW + 1_000_000) if not stdin.isatty() else ''
        payload = json.loads(raw) if raw.strip() else {}
        output = decide(home, host, payload if isinstance(payload, dict) else {})
    except Exception as error:  # noqa: BLE001 - a hook must not break the user's session
        try:
            with (home / 'hooks.log').open('a', encoding='utf-8') as handle:
                handle.write(_now() + ' post-tool error: ' + repr(error)[:300] + '\n')
        except OSError:
            pass
        return 0
    if output:
        print(json.dumps(output, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- reading it back

def _row(db, ref):
    row = db.execute('SELECT ref, at, tool, bytes, raw, mode FROM outputs WHERE ref=?', (ref,)).fetchone()
    if not row:
        raise ValueError('No kept output %s (kept: the newest %d, none older than %d days)' % (ref, KEEP_OUTPUTS,
                                                                                               KEEP_DAYS))
    if row[4] is None:
        raise ValueError('%s was only measured (lean measure): its text was not kept' % ref)
    return row


def json_path(data, path):
    """Values at a path such as items[*].title or data.repository.issues.nodes[0]."""
    values = [data]
    for key, index in re.findall(r'\.?([^.\[\]]+)|\[(\*|-?\d+)\]', path.strip().lstrip('$')):
        nxt = []
        for value in values:
            if key:
                if isinstance(value, dict) and key in value:
                    nxt.append(value[key])
                elif isinstance(value, list):
                    nxt.extend(v[key] for v in value if isinstance(v, dict) and key in v)
            elif index == '*':
                if isinstance(value, list):
                    nxt.extend(value)
                elif isinstance(value, dict):
                    nxt.extend(value.values())
            elif isinstance(value, list):
                try:
                    nxt.append(value[int(index)])
                except IndexError:
                    pass
        values = nxt
    return values


def _note_read(db, ref, how, size):
    with db:
        db.execute('INSERT INTO reads (at, ref, how, bytes) VALUES (?,?,?,?)', (_now(), ref, how, size))


def show(home, ref, grep=None, lines=None, path=None, chunk=None, limit=SHOW_CHARS, context=0):
    db = connect(home)
    try:
        raw = _row(db, ref)[4]
        if chunk is not None:
            row = db.execute('SELECT title, body FROM chunks WHERE ref=? AND ord=?', (ref, int(chunk))).fetchone()
            if not row:
                raise ValueError('%s has no chunk %s' % (ref, chunk))
            text, how = '[chunk %s · %s]\n%s' % (chunk, row[0], row[1]), 'chunk'
        elif path:
            data = _json(raw)
            if data is None:
                raise ValueError('%s is not JSON; use --grep or --lines' % ref)
            found = json_path(data, path)
            text, how = '%d value(s) at %s\n%s' % (len(found), path, '\n'.join(_compact(v) for v in found)), 'json'
        elif grep:
            pattern = re.compile(grep, re.I)
            all_lines = raw.splitlines()
            keep_at = set()
            for i, line in enumerate(all_lines):
                if pattern.search(line):
                    keep_at.update(range(max(0, i - context), min(len(all_lines), i + context + 1)))
            picked = ['%d: %s' % (i + 1, all_lines[i][:1000]) for i in sorted(keep_at)]
            text, how = '%d line(s) match %r\n%s' % (len(picked), grep, '\n'.join(picked)), 'grep'
        elif lines:
            match = re.match(r'^\s*(\d+)\s*(?:-\s*(\d+))?\s*$', str(lines))
            if not match:
                raise ValueError('--lines takes A-B, such as 120-180')
            first = int(match.group(1))
            last = int(match.group(2) or first)
            all_lines = raw.splitlines()
            text = '\n'.join('%d: %s' % (i, all_lines[i - 1]) for i in range(max(1, first), min(len(all_lines), last) + 1))
            how = 'lines'
        else:
            text, how = raw, 'show'
        if len(text) > limit:
            text = text[:limit].rsplit('\n', 1)[0] + ('\n... (%s more characters; narrow it with --lines, --grep, '
                                                      '--json or --chunk, or raise --max)' % format(len(text) - limit, ','))
        _note_read(db, ref, how, len(text.encode('utf-8')))
        return text
    finally:
        db.close()


def search(home, query, ref=None, limit=5):
    db = connect(home)
    try:
        terms = list(dict.fromkeys(words(query)))[:12]
        if not terms:
            raise ValueError('Give a few words to search for')
        rows = []
        if _fts(db):
            match = ' OR '.join('"%s"' % t.replace('"', '') for t in terms)
            sql = ('SELECT chunks.ref, chunks.ord, chunks.title, chunks.body, outputs.tool, bm25(chunks) FROM chunks '
                   'JOIN outputs ON outputs.ref=chunks.ref WHERE chunks MATCH ?')
            args = [match]
            if ref:
                sql += ' AND chunks.ref=?'
                args.append(ref)
            rows = db.execute(sql + ' ORDER BY bm25(chunks) LIMIT ?', args + [int(limit)]).fetchall()
        if not rows:
            like = ' OR '.join(['lower(body) LIKE ?'] * len(terms))
            sql = ('SELECT chunks.ref, chunks.ord, chunks.title, chunks.body, outputs.tool, 0 FROM chunks '
                   'JOIN outputs ON outputs.ref=chunks.ref WHERE (%s)' % like)
            args = ['%' + t + '%' for t in terms]
            if ref:
                sql += ' AND chunks.ref=?'
                args.append(ref)
            rows = db.execute(sql + ' ORDER BY outputs.at DESC LIMIT ?', args + [int(limit)]).fetchall()
        out = ['%d match(es) for: %s' % (len(rows), ', '.join(terms))]
        for r_ref, ordinal, title, body, tool, _ in rows:
            snippet = body if len(body) <= SEARCH_SNIPPET else around(body, query, SEARCH_SNIPPET) + \
                '\n  ... (the whole chunk: lean show %s --chunk %s)' % (r_ref, ordinal)
            out.append('[%s · chunk %s · %s · %s]\n%s' % (r_ref, ordinal, title, tool, snippet))
        text = '\n'.join(out)
        _note_read(db, ref, 'search', len(text.encode('utf-8')))
        return text
    finally:
        db.close()


def stats(home, days=7):
    db = connect(home)
    try:
        since = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(time.time() - days * 86400))
        rows = db.execute('SELECT category, tool, mode, COUNT(*), SUM(bytes), SUM(delivered) FROM outputs WHERE at>=? '
                          'GROUP BY category, tool, mode ORDER BY SUM(bytes) DESC', (since,)).fetchall()
        reads = db.execute('SELECT how, COUNT(*), SUM(bytes) FROM reads WHERE at>=? GROUP BY how', (since,)).fetchall()
        total = {'outputs': 0, 'bytes': 0, 'delivered': 0}
        tools = []
        for kind, tool, mode, count, size, delivered in rows:
            total['outputs'] += count
            total['bytes'] += size or 0
            total['delivered'] += delivered or 0
            tools.append({'category': kind, 'tool': tool, 'mode': mode, 'outputs': count, 'bytes': size,
                          'delivered': delivered})
        read_bytes = sum(r[2] or 0 for r in reads)
        saved = total['bytes'] - total['delivered'] - read_bytes
        return {'days': days, 'total': total, 'reads': {r[0]: {'count': r[1], 'bytes': r[2]} for r in reads},
                'saved_bytes': saved, 'saved_share': round(saved / total['bytes'], 3) if total['bytes'] else None,
                'note': 'saved = bytes the outputs had - bytes delivered instead - bytes read back with show/search; '
                        'each byte not delivered is also not re-read on every later request',
                'tools': tools[:30], 'db': str(db_path(home))}
    finally:
        db.close()


def _kept_digest(store, text, tool, intent, session, cwd, category):
    """The digest of an output given to lean run or lean put, after keeping it whole; None when it is small."""
    size = len(text.encode('utf-8', 'replace'))
    settings = effective(store, session)
    if size < settings['at']:
        return None
    from .attach import orbit_command
    ref = new_ref(session, tool, intent, size)
    digest, chunks = build(text[:MAX_RAW], intent, ref, tool, settings['digest'], orbit_command(store))
    keep(store.home, ref, text[:MAX_RAW], chunks, {'session': session, 'host': None, 'tool': tool, 'category': category,
                                                  'cwd': cwd or os.getcwd(), 'bytes': size,
                                                  'delivered': len(digest.encode('utf-8')), 'intent': intent}, 'on')
    return digest


def run(store, argv=None, shell=None, cwd=None, timeout=None, label=None, session=None):
    """lean run: an external fetch run here; a large output is kept and its digest printed. Exit code as the command.

    An explicit command: it works whatever the mode (the mode decides what the hook does to the host's tools)."""
    if not argv and not shell:
        raise ValueError('Give the command after --, or --shell STRING')
    started = time.time()
    try:
        done = subprocess.run(shell if shell else argv, shell=bool(shell), cwd=cwd or None, capture_output=True,
                              timeout=timeout)
        code = done.returncode
        out = done.stdout.decode('utf-8', 'replace')
        err = done.stderr.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired as expired:
        code = 124
        out = (expired.stdout or b'').decode('utf-8', 'replace')
        err = (expired.stderr or b'').decode('utf-8', 'replace') + '\n(timed out after %ss)' % timeout
    text = out + (('\n[stderr]\n' + err) if err.strip() else '')
    command = shell or ' '.join(argv)
    digest = _kept_digest(store, text, 'lean run' + (':' + label if label else ''), command + ' ' + (label or ''),
                          session, cwd, 'run')
    if digest is None:
        return code, text
    return code, digest + '\n(exit %d in %.1fs)' % (code, time.time() - started)


def put(store, text, label=None, session=None, intent='', cwd=None):
    """lean put: an output a script already holds (Code Mode: a fetch, an MCP result) kept whole, its digest returned.

    Inside Claude Code's Code Mode or a Codex exec script the hook stays out (the script receives each output), so a
    script that fetched something large pipes it here and returns the digest instead. A small output comes back as it
    is. Like lean run, it works whatever the mode."""
    if not isinstance(text, str) or not text:
        raise ValueError('lean put reads the output from stdin or --file')
    digest = _kept_digest(store, text, 'lean put' + (':' + label if label else ''),
                          ' '.join(part for part in (label, intent) if part), session, cwd, 'put')
    return text if digest is None else digest


def session_line(store, payload, host, environ=None):
    """One line at SessionStart when Lean is on for this session: what changed and the way back to the whole text."""
    env = os.environ if environ is None else environ
    if _off_here(env):
        return None
    session = (payload or {}).get('session_id')
    settings = effective(store, session, env)
    if settings['mode'] != 'on':
        return None
    from .attach import orbit_command
    cmd = orbit_command(store)
    size = '%dk' % (settings['at'] // 1000) if settings['at'] % 1000 == 0 else str(settings['at'])
    back = "`%s lean show REF --grep RE | --json PATH | --lines A-B` or `%s lean search 'words' --ref REF`" % (cmd, cmd)
    put_hint = ("pipe a large outside fetch through `%s lean put --label NAME --for 'words you look for'` (or run it as "
                "`%s lean run -- curl ...`): it prints the shape, the matching parts and a REF" % (cmd, cmd))
    if host == 'claude' and (env.get(CODE_MODE_ENV) or '').strip().lower() in ('1', 'true', 'on', 'yes'):
        return ('[Orbit lean] on, Code Mode: your scripts receive tool outputs unchanged. To keep one out of the '
                'conversation, %s; the rest: %s.' % (put_hint, back))
    if host == 'codex':
        # Codex 0.177.4 calls MCP tools from exec scripts, which receive the output unchanged (decide); a direct MCP
        # call is still shortened.
        return ('[Orbit lean] on: an MCP output over %s that reaches you directly comes as its shape, an index and the '
                'parts that match, with a REF; inside an exec script outputs reach the script unchanged, so %s; the '
                'rest: %s.' % (size, put_hint, back))
    line = ('[Orbit lean] on: an output over %s from an MCP tool, WebFetch or a network shell command (curl, gh, '
            'aws...) reaches you as its shape, an index and the parts that match, with a REF; the whole text is kept: '
            '%s. Read back only what the digest lacks.' % (size, back))
    return line


def view(store, session=None, how=None, environ=None, changed=None):
    env = os.environ if environ is None else environ
    data = _file_settings(store.home)
    section = _section(data)
    from .offload import session_override
    from .attach import hook_status
    problems = []
    if section.get('mode') is not None and mode_value(section.get('mode')) is None:
        problems.append('lean.mode = %r is not on, off or measure (ignored)' % (section.get('mode'),))
    if section.get('at') is not None and size_value(section.get('at')) is None:
        problems.append('lean.at = %r is not a size between 2k and 2m (ignored)' % (section.get('at'),))
    for key in ('skip', 'patterns'):
        for pattern in _list(section, key):
            try:
                re.compile(pattern)
            except re.error as error:
                problems.append('lean.%s: %r is not a regular expression (%s; ignored)' % (key, pattern, error))
    if env.get(ENV) and mode_value(env.get(ENV)) is None:
        problems.append('%s=%r is not on, off or measure (ignored)' % (ENV, env.get(ENV)))
    here = effective(store, session, env, data)
    here.update(session=session, session_from=how)
    if (env.get(CODE_MODE_ENV) or '').strip().lower() in ('1', 'true', 'on', 'yes'):
        here['code_mode'] = 'on: Lean stays out (a script receives each tool output, not the model)'
    hooks = {}
    for name in HOSTS:
        status = hook_status(name)
        hooks[name] = {'post_tool_hook': 'PostToolUse' in (status.get('events') or []), 'file': status.get('file')}
    path = db_path(store.home)
    kept = None
    if path.exists():
        db = connect(store.home)
        try:
            kept = db.execute('SELECT COUNT(*), COALESCE(SUM(length(raw)),0) FROM outputs').fetchone()
        finally:
            db.close()
    return {'here': here, 'session': (session_override(store, session, SESSION_TABLE) or None) if session else None,
            'global': {k: section.get(k) for k in ('mode', 'at', 'digest', 'skip', 'patterns') if k in section},
            'built_in': dict(BUILT_IN, skip=list(SKIP_BUILT_IN)), 'environment': env.get(ENV),
            'sources': {'mcp': 'every mcp__ tool but the skipped ones', 'web': 'WebFetch',
                        'net': 'Bash whose last stage starts with one of: ' + ', '.join(sorted(NET_WORDS))},
            'hooks': hooks, 'problems': problems,
            'index': {'path': str(path), 'outputs': kept[0] if kept else 0, 'raw_bytes': kept[1] if kept else 0},
            'changed': changed}
