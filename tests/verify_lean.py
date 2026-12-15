#!/usr/bin/env python3
"""Model-free check of Lean: a large output from an outside source kept whole outside the conversation (§lean).

Why (2026-12-15): context-mode's benchmarks showed that MCP, browser and API replies of 10 KB and more rarely need to
reach the model whole, while source reading and debugging gain nothing from being shortened. So Lean shortens outside
sources only, adds no tool to the session, keeps every byte for the way back, and is off unless switched on.

Everything drives the real command line (bin/cosmos-orbit), the PostToolUse hook included, with the host's own payload
shapes. Each rule has a control. Nothing starts a model or touches the live Orbit home or host settings: the store,
CLAUDE_CONFIG_DIR and CODEX_HOME are temporary folders. On a checkout without Lean every check fails one by one.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
os.environ['ORBIT_MACHINE'] = 'off'
STRIP = ('ORBIT', 'COSMOS_ORBIT', 'ORBIT_LEAN', 'ORBIT_OFFLOAD', 'ORBIT_HANDOFF_AT', 'HARNESS_HOME', 'TMUX', 'TMUX_PANE',
         'CMUX_PANEL_ID', 'CMUX_SURFACE_ID', 'CMUX_BUNDLED_CLI_PATH', 'CLAUDECODE', 'CLAUDE_CODE_SESSION_ID',
         'CODEX_THREAD_ID', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'CLAUDE_CODE_EXPERIMENTAL_CODE_MODE')
for _name in STRIP:
    os.environ.pop(_name, None)  # these runs stand for a plain terminal; each check adds what it needs
CLI = [sys.executable, str(ROOT / 'bin' / 'cosmos-orbit')]
try:
    from harness import lean  # noqa: E402
except ImportError:            # a checkout without Lean: the checks below fail one by one, none crashes
    lean = None

FAILED = []
NEEDLE = 'NEEDLE-ZEBRA-4417'


def check(name, condition, detail=''):
    print(('  ok  ' if condition else '  FAIL') + ' ' + name + ((' — ' + str(detail)[:300]) if detail and not condition else ''))
    if not condition:
        FAILED.append(name)


class Env:
    def __init__(self, base):
        self.base = base
        self.home = base / 'home'
        self.vars = dict(os.environ, CLAUDE_CONFIG_DIR=str(base / 'claude'), CODEX_HOME=str(base / 'codex'))

    def run(self, args, stdin=None, **extra):
        env = dict(self.vars)
        for key, value in extra.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return subprocess.run(CLI + ['--home', str(self.home)] + list(args), input=stdin, capture_output=True,
                              text=True, cwd=str(self.base), env=env, timeout=120)

    def view(self, *args, **extra):
        result = self.run(['lean'] + list(args), **extra)
        try:
            return json.loads(result.stdout)
        except ValueError:
            return {'error': result.stderr.strip()[-300:], 'code': result.returncode}

    def hook(self, payload, host='claude', **extra):
        result = self.run(['hook', 'post-tool', '--host', host], stdin=json.dumps(payload) if not isinstance(payload, str)
                          else payload, **extra)
        try:
            out = json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError:
            out = {'unreadable': result.stdout}
        return result.returncode, out


def issues(n=120, needle_at=77):
    """A GitHub-like reply: a list of issues, one of which carries the needle deep in its body."""
    return [{'id': 1000 + i, 'number': i, 'title': 'Issue %d about the checkout flow' % i,
             'state': 'open' if i % 3 else 'closed', 'user': {'login': 'user%d' % (i % 7)},
             'body': ('The page loads slowly when the cart has many items. ' * 6)
             + (' The cause is %s in the payment step.' % NEEDLE if i == needle_at else '')}
            for i in range(n)]


def mcp(text, tool='mcp__github__list_issues', session='s-lean', query='open issues', **more):
    return dict({'session_id': session, 'hook_event_name': 'PostToolUse', 'tool_name': tool,
                 'tool_input': {'query': query}, 'tool_response': [{'type': 'text', 'text': text}],
                 'cwd': '/tmp'}, **more)


def updated(out, field='updatedToolOutput'):
    return ((out or {}).get('hookSpecificOutput') or {}).get(field)


def digest_text(value):
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return value[0].get('text') or ''
    if isinstance(value, dict):
        return value.get('stdout') or value.get('result') or json.dumps(value)
    return value if isinstance(value, str) else ''


def ref_of(text):
    import re
    found = re.search(r'\bas (L[0-9a-f]{7})\b', text or '')
    return found.group(1) if found else None


def switch(env, base, store):
    print('① the switch: off by default; session, ORBIT_LEAN and --global; reset')
    here = env.view().get('here') or {}
    check('built in: off (nothing changes until it is switched on)', here.get('mode') == 'off'
          and here.get('mode_source') == 'built-in', here)
    on = env.view('on', CLAUDE_CODE_SESSION_ID='s-a').get('here') or {}
    check('lean on in a session: on for that session', on.get('mode') == 'on' and on.get('mode_source') == 'session', on)
    other = env.view(CLAUDE_CODE_SESSION_ID='s-b').get('here') or {}
    check('control: another session stays off', other.get('mode') == 'off', other)
    by_env = env.view(CLAUDE_CODE_SESSION_ID='s-b', ORBIT_LEAN='on').get('here') or {}
    check('ORBIT_LEAN=on: on where the session set nothing', by_env.get('mode') == 'on'
          and by_env.get('mode_source') == 'environment', by_env)
    off = env.view('off', CLAUDE_CODE_SESSION_ID='s-a', ORBIT_LEAN='on').get('here') or {}
    check('the session beats ORBIT_LEAN (off in the session wins over on in the environment)',
          off.get('mode') == 'off' and off.get('mode_source') == 'session', off)
    glob = env.view('measure', '--global')
    data = json.loads((env.home / 'settings.json').read_text()) if (env.home / 'settings.json').exists() else {}
    check('--global measure: written to <home>/settings.json section lean', (data.get('lean') or {}).get('mode') == 'measure'
          and (glob.get('here') or {}).get('mode') == 'measure', data)
    sized = env.view('--at', '10k', CLAUDE_CODE_SESSION_ID='s-a').get('here') or {}
    check('--at 10k in a session: the trigger size there', sized.get('at') == 10000 and sized.get('at_source') == 'session',
          sized)
    bad = env.run(['lean', '--at', 'huge'], CLAUDE_CODE_SESSION_ID='s-a')
    check('control: an unreadable size is refused, not stored', bad.returncode != 0 and 'size' in bad.stderr.lower(),
          bad.stderr)
    problems = env.view(ORBIT_LEAN='sometimes').get('problems') or []
    check('an unreadable ORBIT_LEAN is named as a problem (and ignored)', any('ORBIT_LEAN' in p for p in problems), problems)
    env.view('reset', CLAUDE_CODE_SESSION_ID='s-a')
    env.view('reset', '--global')
    back = env.view(CLAUDE_CODE_SESSION_ID='s-a').get('here') or {}
    check('reset (session and --global): back to built in off, 6k', back.get('mode') == 'off' and back.get('at') == 6000,
          back)


def install(env, base, store):
    print('② hooks install / uninstall: PostToolUse on both hosts, the rest untouched')
    (base / 'claude').mkdir(exist_ok=True)
    foreign = {'matcher': 'Read', 'hooks': [{'type': 'command', 'command': '/opt/my-post-hook'}]}
    (base / 'claude' / 'settings.json').write_text(json.dumps({'hooks': {'PostToolUse': [foreign]}}))
    for _ in range(2):
        installed = env.run(['hooks', 'install', '--host', 'claude', '--host', 'codex'])
    claude = json.loads((base / 'claude' / 'settings.json').read_text())['hooks']
    codex = json.loads((base / 'codex' / 'hooks.json').read_text())['hooks']

    def ours(entries):
        return [e for e in entries if any('hook post-tool' in str(h.get('command')) for h in e.get('hooks') or [])]
    mine = ours(claude.get('PostToolUse', []))
    check('Claude Code: one PostToolUse entry of ours after two installs, matcher mcp__.*|WebFetch|Bash',
          installed.returncode == 0 and len(mine) == 1 and mine[0]['matcher'] == 'mcp__.*|WebFetch|Bash'
          and '--host claude' in mine[0]['hooks'][0]['command'], claude.get('PostToolUse'))
    check('… quiet (no status line) with a short timeout', mine and 'statusMessage' not in mine[0]['hooks'][0]
          and mine[0]['hooks'][0].get('timeout', 99) <= 10, mine)
    check('control: the user\'s own PostToolUse hook is kept', foreign in claude.get('PostToolUse', []))
    check('control: the existing PreToolUse hook is still installed (Bash|Agent|Task)',
          any(e.get('matcher') == 'Bash|Agent|Task' for e in claude.get('PreToolUse', [])), claude.get('PreToolUse'))
    mine = ours(codex.get('PostToolUse', []))
    check('Codex: one PostToolUse entry of ours, matcher mcp__.* (Codex replaces MCP output only)',
          len(mine) == 1 and mine[0]['matcher'] == 'mcp__.*' and '--host codex' in mine[0]['hooks'][0]['command'],
          codex.get('PostToolUse'))
    status = json.loads(env.run(['hooks', 'status', '--host', 'claude']).stdout or '{}').get('claude') or {}
    check('hooks status lists PostToolUse', 'PostToolUse' in (status.get('events') or []), status)
    env.run(['hooks', 'uninstall', '--host', 'claude', '--host', 'codex'])
    claude = json.loads((base / 'claude' / 'settings.json').read_text()).get('hooks') or {}
    codex = json.loads((base / 'codex' / 'hooks.json').read_text()).get('hooks') or {}
    check('uninstall removes ours from both hosts and keeps the user\'s', not ours(claude.get('PostToolUse', []))
          and not ours(codex.get('PostToolUse', [])) and foreign in claude.get('PostToolUse', []), claude)


def hook(env, base, store):
    print('③ the hook: outside sources only, the whole text kept, the way back verbatim')
    raw = json.dumps(issues())
    code, out = env.hook(mcp(raw))
    check('off (built in): a %d-byte MCP reply passes untouched (no output, exit 0)' % len(raw.encode()),
          code == 0 and out is None, out)
    env.view('on', '--session', 's-lean')
    code, out = env.hook(mcp(raw, query='payment step ' + NEEDLE))
    new = updated(out)
    text = digest_text(new)
    ref = ref_of(text)
    check('on: the MCP reply is replaced in its own shape (one text block)', isinstance(new, list) and len(new) == 1
          and new[0].get('type') == 'text', out)
    check('… by a digest of at most ~2.5 KB (from %d bytes)' % len(raw.encode()), 0 < len(text.encode()) <= 2600,
          len(text.encode()))
    check('… that names a REF and the way back', ref is not None and 'lean show ' + str(ref) in text, text[:300])
    check('… that shows the item list as an index (ids and titles)', 'number=5' in text and 'Issue 5' in text, text[:600])
    check('… and the part that matches the call (the needle in item 77)', NEEDLE in text, text[-800:])
    whole = env.run(['lean', 'show', str(ref), '--max', '10000000'])
    check('lean show REF: the whole reply, byte for byte', whole.returncode == 0 and whole.stdout.rstrip('\n') == raw,
          (whole.returncode, len(whole.stdout), len(raw)))
    picked = env.run(['lean', 'show', str(ref), '--json', '[77].body'])
    check('lean show --json PATH: one value', picked.returncode == 0 and NEEDLE in picked.stdout
          and picked.stdout.startswith('1 value'), picked.stdout[:200])
    found = env.run(['lean', 'search', NEEDLE, '--ref', str(ref)])
    check('lean search: the chunk with the words', found.returncode == 0 and NEEDLE in found.stdout, found.stdout[:200])
    missing = env.run(['lean', 'show', 'Lffffff0'])
    check('control: an unknown REF is an error that says so (exit 2)', missing.returncode == 2
          and 'No kept output' in missing.stderr, missing.stderr)
    blind = env.hook(mcp(raw, query='open issues', transcript_path=None))[1]
    check('control: a call whose words do not reach the needle still gets the shape and index',
          'Index' in digest_text(updated(blind)), digest_text(updated(blind))[:300])

    page = '<!doctype html><html><body>' + ''.join('<p>Paragraph %d of the long page.</p>' % i for i in range(900)) + \
        '<p>The answer is %s.</p></body></html>' % NEEDLE
    response = {'bytes': len(page), 'code': 200, 'codeText': 'OK', 'result': page, 'durationMs': 80,
                'url': 'https://example.com/x'}
    out = env.hook({'session_id': 's-lean', 'tool_name': 'WebFetch', 'tool_input': {'url': 'https://example.com/x',
                    'prompt': 'what is the answer'}, 'tool_response': response})[1]
    new = updated(out) or {}
    check('WebFetch: result replaced, the other fields kept (the host checks the shape)',
          set(new) == set(response) and new.get('url') == response['url'] and len(new.get('result', '')) < 2600, new.keys())
    check('… and the answer near the end of the page is in the digest (HTML read as text)', NEEDLE in new.get('result', ''),
          new.get('result', '')[-400:])

    stdout = '\n'.join('{"sha": "%040d", "message": "commit %d"}' % (i, i) for i in range(400))
    bash = {'stdout': stdout, 'stderr': '', 'interrupted': False, 'isImage': False}
    out = env.hook({'session_id': 's-lean', 'tool_name': 'Bash', 'tool_input': {
        'command': 'cd repo && gh api repos/o/r/commits --paginate | jq -c .'}, 'tool_response': bash})[1]
    new = updated(out) or {}
    check('Bash whose last stage is the network (gh api ... | jq): stdout replaced, its keys kept',
          set(bash) <= set(new) and len(new.get('stdout', '')) < 2600 and new.get('interrupted') is False, new)
    for label, command in (('cat of a large local file', 'cat build/app.log'),
                           ('a fetch followed by a local script', 'curl -o f.json https://x && python3 parse.py f.json'),
                           ('gh auth status (local)', 'gh auth status'), ('python3 tests', 'python3 -m pytest -q')):
        out = env.hook({'session_id': 's-lean', 'tool_name': 'Bash', 'tool_input': {'command': command},
                        'tool_response': bash})[1]
        check('control: %s is never touched' % label, out is None, out)
    for tool, response in (('Read', {'type': 'text', 'file': {'filePath': '/x.py', 'content': stdout}}),
                           ('Grep', {'mode': 'content', 'content': stdout}), ('Edit', {'filePath': '/x.py'})):
        out = env.hook({'session_id': 's-lean', 'tool_name': tool, 'tool_input': {}, 'tool_response': response})[1]
        check('control: %s (code reading and editing) is never touched' % tool, out is None, out)

    small = json.dumps(issues(8))
    check('control: an MCP reply under the trigger size (%d bytes) passes untouched' % len(small),
          env.hook(mcp(small))[1] is None)
    check('control: an MCP error passes untouched', env.hook(dict(mcp(raw), tool_response={
        'isError': True, 'content': [{'type': 'text', 'text': raw}]}))[1] is None)
    check('control: an MCP reply with an image passes untouched', env.hook(dict(mcp(raw), tool_response=[
        {'type': 'text', 'text': raw}, {'type': 'image', 'data': 'AAAA', 'mimeType': 'image/png'}]))[1] is None)
    check('control: the memory MCP (mcp__brain__) is skipped as local reading',
          env.hook(mcp(raw, tool='mcp__brain__recall'))[1] is None)
    check('control: Code Mode (CLAUDE_CODE_EXPERIMENTAL_CODE_MODE=1): the script receives the output, Lean stays out',
          env.hook(mcp(raw), CLAUDE_CODE_EXPERIMENTAL_CODE_MODE='1')[1] is None)
    check('control: a call nested in a script (parent_tool_use_id) stays as it is',
          env.hook(mcp(raw, parent_tool_use_id='toolu_x'))[1] is None)
    check('control: ORBIT=off in the session: nothing', env.hook(mcp(raw), ORBIT='off')[1] is None)
    code, out = env.hook('{not json')
    check('control: an unreadable event: exit 0 and nothing (a hook never breaks the session)', code == 0 and out is None)

    out = env.hook(mcp(raw), host='codex')[1]
    check('Codex: the MCP reply comes back as updatedMCPToolOutput', isinstance(updated(out, 'updatedMCPToolOutput'), list)
          and updated(out) is None, out)
    out = env.hook(mcp(raw, tool_use_id='exec-2f5ce95c-6cbf-4ffa-83bb-e8ceaecaddc7'), host='codex')[1]
    check('control: Codex MCP call made inside an exec script (tool_use_id exec-...): the script receives it, untouched',
          out is None, out)
    out = env.hook({'session_id': 's-lean', 'tool_name': 'Bash', 'tool_input': {'command': 'curl https://x'},
                    'tool_response': bash}, host='codex')[1]
    check('control: Codex shell output is left to Codex (it cuts it itself)', out is None, out)

    hooks_log = env.home / 'hooks.log'
    before = len(hooks_log.read_text()) if hooks_log.exists() else 0
    procs = [subprocess.Popen(CLI + ['--home', str(env.home), 'hook', 'post-tool', '--host', 'claude'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              env=env.vars, cwd=str(base)) for _ in range(8)]
    outs = [p.communicate(json.dumps(mcp(raw, query='payment')), timeout=120)[0] for p in procs]
    log = hooks_log.read_text()[before:] if hooks_log.exists() else ''
    check('8 hooks at once on one index: every one replaced its output, none logged an error',
          all('[Orbit lean]' in o for o in outs) and 'post-tool error' not in log, [len(o) for o in outs] + [log[-200:]])
    env.view('--at', '60k', '--session', 's-lean')
    check('--at 60k: a %d-byte reply passes untouched' % len(raw.encode()), env.hook(mcp(raw))[1] is None)
    env.view('reset', '--session', 's-lean')
    env.view('measure', '--session', 's-m')
    before = (env.view('stats').get('total') or {}).get('outputs', 0)
    out = env.hook(mcp(raw, session='s-m'))[1]
    after = env.view('stats')
    check('measure: nothing replaced, but the output is counted', out is None
          and (after.get('total') or {}).get('outputs', 0) == before + 1, after.get('total'))
    measured = [t for t in after.get('tools') or [] if t.get('mode') == 'measure']
    check('… as measure, its text not kept', measured and measured[0].get('outputs') == 1, after.get('tools'))
    check('stats: the bytes the outputs had and the bytes delivered instead', (after.get('total') or {}).get('bytes', 0)
          > 4 * (after.get('total') or {}).get('delivered', 1), after.get('total'))


def code_mode(env, base, store):
    print('④ Code Mode: lean put / lean run, explicit, whatever the mode')
    raw = json.dumps({'data': {'items': issues()}})
    put = env.run(['lean', 'put', '--label', 'issues', '--for', 'payment ' + NEEDLE], stdin=raw)
    ref = ref_of(put.stdout)
    check('lean put (stdin): a digest with a REF, with Lean off', put.returncode == 0 and ref is not None
          and len(put.stdout.encode()) <= 2700, put.stdout[:300] + put.stderr[-200:])
    check('… the item list found under data.items and the needle shown', 'data.items' in put.stdout and NEEDLE in put.stdout,
          put.stdout[:400])
    whole = env.run(['lean', 'show', str(ref), '--max', '10000000'])
    check('… lean show gives it back byte for byte', whole.stdout.rstrip('\n') == raw, (len(whole.stdout), len(raw)))
    (base / 'reply.json').write_text(raw)
    put = env.run(['lean', 'put', '--file', str(base / 'reply.json')])
    check('lean put --file: the same', ref_of(put.stdout) is not None, put.stdout[:200])
    small = env.run(['lean', 'put'], stdin='{"ok": true}\n')
    check('control: a small output comes back as it is', small.stdout.rstrip('\n') == '{"ok": true}', small.stdout)
    empty = env.run(['lean', 'put'], stdin='')
    check('control: nothing on stdin is an error that says so', empty.returncode != 0 and 'stdin' in empty.stderr,
          empty.stderr)
    (base / 'big.txt').write_text('\n'.join('line %d of the log' % i for i in range(2000)))
    ran = env.run(['lean', 'run', '--label', 'log', '--shell', 'cat big.txt; exit 3'])
    check('lean run: a large output kept, its digest printed, the exit code kept', ran.returncode == 3
          and ref_of(ran.stdout) is not None and '(exit 3' in ran.stdout, (ran.returncode, ran.stdout[-200:]))


def notice(env, base, store):
    print('⑤ SessionStart: one line when Lean is on, none when it is off')

    def start(host='claude', session='s-n', **extra):
        result = env.run(['hook', 'session-start', '--host', host], stdin=json.dumps({
            'session_id': session, 'source': 'startup', 'hook_event_name': 'SessionStart', 'cwd': str(base)}), **extra)
        try:
            data = json.loads(result.stdout) if result.stdout.strip() else {}
        except ValueError:
            data = {}
        return ((data.get('hookSpecificOutput') or {}).get('additionalContext')) or ''
    check('control: off: no Lean line at session start', '[Orbit lean]' not in start())
    env.view('on', '--session', 's-n')
    line = start()
    check('on: one line naming the sources and the way back', line.count('[Orbit lean]') == 1 and 'lean show REF' in line
          and 'WebFetch' in line, line)
    line = start(CLAUDE_CODE_EXPERIMENTAL_CODE_MODE='1')
    check('on in Code Mode: the line says the hook stays out and names lean put', 'Code Mode' in line
          and 'lean put' in line, line)
    line = start(host='codex')
    check('on in Codex: MCP called directly, exec scripts unchanged, and lean put for them', 'MCP output' in line
          and 'exec script' in line and 'WebFetch' not in line and 'lean put' in line, line)
    check('control: ORBIT_LEAN=on with no session value also speaks', '[Orbit lean]' in start(session='s-other',
                                                                                              ORBIT_LEAN='on'))


def words(env, base, store):
    print('⑥ which shell commands are the network (the last stage decides)')
    cases = {'cd x && curl -s https://api.x/y | jq .': 'curl', 'curl -o f https://x && python3 parse.py f': None,
             'gh api repos/o/r/issues': 'gh', 'gh auth status': None, 'sudo -E aws s3 ls s3://b': 'aws',
             'git log --oneline': None, 'FOO=1 timeout 30 kubectl get pods -A': 'kubectl', 'cat curl.txt': None}
    for command, expected in cases.items():
        got = lean.network_word(command) if lean else 'no lean'
        check('%r -> %s' % (command, expected), got == expected, got)


def main():
    base = Path(tempfile.mkdtemp(prefix='orbit-lean-'))
    env = Env(base)
    from harness.store import Store
    store = Store(env.home)
    for section in (switch, install, hook, code_mode, notice, words):
        try:
            section(env, base, store)
        except Exception:  # noqa: BLE001 - a section that cannot finish fails as one check; the next still runs
            import traceback
            check('%s: ran to the end' % section.__name__, False, traceback.format_exc()[-300:])
    store.close()
    shutil.rmtree(base, ignore_errors=True)
    print('\n' + ('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS') + ' · ' + str(base))
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
