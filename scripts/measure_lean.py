#!/usr/bin/env python3
"""What Lean would change on this machine's own transcripts: read only, no model.

For every tool result a Claude Code or Codex session received in the last N days it records the tool, the bytes the
model got, and how many model requests re-read that result before the conversation was compacted or ended (each
later request carries the whole conversation). It then applies Lean's rule (harness/lean.py: outside sources only,
from the trigger size, on the hosts that can replace them) and reports, per source, what would have reached the model
instead. Code reading, edits and ordinary shell output are reported for comparison and left alone, as Lean leaves them.

Code Mode (Claude Code's REPL and Poll, Codex's exec) gets a split of its own: the hook stays out of it, since a script
receives each tool's output there, so its results are sorted by what the script did (an outside fetch, code reading,
other) and the 'put' columns say what `cosmos-orbit lean put` would save if each large outside fetch were piped through it.
A Poll result belongs to the REPL scripts sent since the previous Poll. The sorting reads the script's text with two
patterns (CM_EXTERNAL first, then CM_CODE): an estimate, not a trace of each call inside the script.

Usage: python3 scripts/measure_lean.py [--days 30] [--at 6000] [--digest 2400] [--json OUT]
                                       [--claude ~/.claude/projects] [--codex ~/.codex/sessions]
"""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness import lean  # noqa: E402

READ = {'Read', 'Grep', 'Glob', 'NotebookRead', 'LSP', 'LS'}
EDIT = {'Edit', 'Write', 'MultiEdit', 'NotebookEdit', 'apply_patch'}
SHELL = {'Bash', 'shell', 'exec_command', 'local_shell', 'shell_command', 'unified_exec', 'write_stdin'}
CODE_MODE = {'REPL', 'exec', 'Poll'}
AGENT = {'Agent', 'Task', 'spawn_agent', 'wait_agent', 'send_input'}
MSG_ID = re.compile(r'"id":"(msg_[A-Za-z0-9]+)"')
# What a Code Mode script did, read from its text: an outside fetch wins over code reading when it has both.
CM_EXTERNAL = re.compile(r'mcp__|WebFetch|WebSearch|\bcurl\b|\bwget\b|\bgh\s+(api|pr|issue|run|search|release|repo)|'
                         r'playwright|browser_|claude-in-chrome|fetch\(|https?://|tools\[|searchTools|\baws\b|'
                         r'\bgcloud\b|firebase|stripe', re.I)
CM_CODE = re.compile(r'\bfile\(|\.slice\(|\bsed -n|\bcat\s|git\s+(show|diff|log)|\brg\b|\bgrep\b|Read\(|\bhead\b|'
                     r'\btail\b|\bfind\b', re.I)
MAX_FILE = 600_000_000


def kind_of(host, tool, tool_input):
    kind, _ = lean.category(tool if host == 'claude' or not tool.startswith('shell') else 'Bash', tool_input)
    if kind:
        return kind
    if tool in CODE_MODE:
        script = ''
        if isinstance(tool_input, dict):
            script = tool_input.get('code') or tool_input.get('command') or ''
        elif isinstance(tool_input, str):
            script = tool_input
        if not isinstance(script, str):
            script = json.dumps(script)
        if CM_EXTERNAL.search(script):
            return 'cm-external'
        return 'cm-code-read' if CM_CODE.search(script) else 'cm-other'
    if tool in READ:
        return 'read'
    if tool in EDIT:
        return 'edit'
    if tool in SHELL:
        return 'shell'
    if tool in AGENT:
        return 'agent'
    return 'other'


def _text(content):
    if isinstance(content, str):
        return len(content.encode('utf-8', 'replace')), 0
    size = images = 0
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                if block.get('type') in ('text', 'input_text', 'output_text') and isinstance(block.get('text'), str):
                    size += len(block['text'].encode('utf-8', 'replace'))
                elif block.get('type') in ('image', 'input_image'):
                    images += 1
            elif isinstance(block, str):
                size += len(block.encode('utf-8', 'replace'))
    return size, images


def claude_file(path):
    """[(tool, input, bytes, index)], [request indices], [boundary indices]"""
    calls, results, requests, bounds = {}, [], [], []
    seen = set()
    pending = []        # REPL scripts sent since the last Poll: a Poll result is theirs
    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        for index, line in enumerate(handle):
            if '"type":"api-request-blob"' in line or '"isVirtual":true' in line:
                continue        # a copy of a request, or a call made inside a Code Mode script: never seen as such
            if '"compact_boundary"' in line or '"isCompactSummary":true' in line:
                bounds.append(index)
            if '"type":"assistant"' in line:
                match = MSG_ID.search(line)
                if match and match.group(1) not in seen:
                    seen.add(match.group(1))
                    requests.append(index)
            if '"tool_use"' not in line and '"tool_result"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            content = (row.get('message') or {}).get('content')
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_use':
                    name, tool_input = block.get('name') or '', block.get('input')
                    if name == 'REPL' and isinstance(tool_input, dict):
                        pending.append(str(tool_input.get('code') or ''))
                    elif name == 'Poll':
                        tool_input = {'code': '\n'.join(pending)}
                        pending = []
                    calls[block.get('id')] = (name, tool_input)
                elif block.get('type') == 'tool_result':
                    tool, tool_input = calls.get(block.get('tool_use_id'), ('?', None))
                    size, images = _text(block.get('content'))
                    results.append((tool, tool_input, size, images, index))
    return results, requests, bounds


def codex_file(path):
    calls, results, requests, bounds = {}, [], [], []
    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        for index, line in enumerate(handle):
            if '"type":"compacted"' in line:
                bounds.append(index)
                continue
            if '"token_count"' in line:
                requests.append(index)
                continue
            if '_call' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            payload = row.get('payload') or {}
            kind = payload.get('type')
            if kind in ('function_call', 'custom_tool_call'):
                name = payload.get('name') or ''
                namespace = payload.get('namespace') or ''
                if namespace.startswith('mcp__'):
                    name = namespace.rstrip('_') + '__' + name
                raw = payload.get('arguments') if kind == 'function_call' else payload.get('input')
                tool_input = raw
                if isinstance(raw, str):
                    try:
                        tool_input = json.loads(raw)
                    except ValueError:
                        tool_input = {'command': raw}
                if isinstance(tool_input, dict) and 'cmd' in tool_input and 'command' not in tool_input:
                    tool_input = dict(tool_input, command=tool_input['cmd'])
                if name in SHELL:
                    name = 'Bash' if name != 'write_stdin' else name
                calls[payload.get('call_id')] = (name, tool_input)
            elif kind in ('function_call_output', 'custom_tool_call_output', 'mcp_tool_call_output'):
                tool, tool_input = calls.get(payload.get('call_id'), (payload.get('name') or '?', None))
                output = payload.get('output')
                if isinstance(output, dict):
                    output = output.get('content') or output.get('output') or json.dumps(output)
                size, images = _text(output)
                results.append((tool, tool_input, size, images, index))
    return results, requests, bounds


def weigh(results, requests, bounds):
    """For each result, the requests after it before the next compaction; and whether the session ran in Code Mode
    (Claude Code's REPL, Codex's exec), where a script receives each tool's output and returns what it chooses."""
    code_mode = any(tool in ('REPL', 'exec') for tool, _, _, _, _ in results)
    out = []
    for tool, tool_input, size, images, index in results:
        stop = min([b for b in bounds if b > index] or [10 ** 12])
        later = sum(1 for r in requests if index < r < stop)
        out.append((tool, tool_input, size, images, later))
    return out, code_mode


def one(job):
    host, path = job
    try:
        if os.path.getsize(path) > MAX_FILE:
            return host, path, None, 'too large'
        reader = claude_file if host == 'claude' else codex_file
        rows, code_mode = weigh(*reader(path))
        return host + ('·code-mode' if code_mode else ''), path, rows, None
    except Exception as error:  # noqa: BLE001 - one unreadable transcript is skipped and counted
        return host, path, None, repr(error)[:200]


def files(root, days, pattern):
    cutoff = time.time() - days * 86400
    root = Path(root).expanduser()
    if not root.is_dir():
        return []
    return [str(p) for p in root.rglob(pattern) if p.stat().st_mtime >= cutoff]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--days', type=int, default=30)
    parser.add_argument('--at', type=int, default=lean.BUILT_IN['at'])
    parser.add_argument('--digest', type=int, default=lean.BUILT_IN['digest'])
    parser.add_argument('--claude', default='~/.claude/projects')
    parser.add_argument('--codex', default='~/.codex/sessions')
    parser.add_argument('--json', dest='json_out')
    parser.add_argument('--workers', type=int, default=8)
    args = parser.parse_args(argv)
    jobs = [('claude', p) for p in files(args.claude, args.days, '*.jsonl')]
    jobs += [('codex', p) for p in files(args.codex, args.days, 'rollout-*.jsonl')]
    started = time.time()
    table = defaultdict(lambda: defaultdict(int))
    tools = defaultdict(lambda: defaultdict(int))
    skipped = []
    sessions = defaultdict(int)
    delivered_cap = args.digest + 250          # the digest and its JSON wrapping
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for host, path, rows, error in pool.map(one, jobs, chunksize=4):
            if rows is None:
                skipped.append((host, path, error))
                continue
            sessions[host] += 1
            for tool, tool_input, size, images, later in rows:
                kind = kind_of(host, tool, tool_input)
                eligible = (kind in ('mcp', 'web', 'net') and not host.endswith('code-mode')
                            and (host == 'claude' or kind == 'mcp'))
                big = size >= args.at
                after = min(size, delivered_cap) if eligible and big else size
                row = table[(host, kind)]
                row['results'] += 1
                row['bytes'] += size
                row['reread'] += size * later
                row['big'] += int(big)
                row['big_bytes'] += size if big else 0
                row['saved'] += size - after
                row['reread_saved'] += (size - after) * later
                row['images'] += images
                if kind == 'cm-external' and big:
                    put_after = min(size, delivered_cap)
                    row['put_saved'] += size - put_after
                    row['put_reread_saved'] += (size - put_after) * later
                if kind in ('mcp', 'web', 'net'):
                    label = tool if kind != 'net' else 'Bash:' + (lean.network_word(
                        (tool_input or {}).get('command') if isinstance(tool_input, dict) else '') or '?')
                    t = tools[(host, label)]
                    t['results'] += 1
                    t['bytes'] += size
                    t['big'] += int(big)
                    t['saved'] += size - after
                    t['reread_saved'] += (size - after) * later
    totals = defaultdict(lambda: defaultdict(int))
    for (host, kind), row in table.items():
        for key, value in row.items():
            totals[host][key] += value
    report = {
        'measured_at': time.strftime('%Y-%m-%d %H:%M:%S %Z'), 'days': args.days, 'at': args.at, 'digest': args.digest,
        'seconds': round(time.time() - started, 1), 'transcripts': dict(sessions), 'skipped': len(skipped),
        'by_kind': {'%s/%s' % k: dict(v) for k, v in sorted(table.items(), key=lambda kv: -kv[1]['bytes'])},
        'totals': {h: dict(v) for h, v in totals.items()},
        'top_tools': [dict(host=h, tool=t, **dict(v)) for (h, t), v in
                      sorted(tools.items(), key=lambda kv: -kv[1]['reread_saved'])[:25]],
        'skipped_files': skipped[:20],
    }
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    print('transcripts: %s · skipped %d · %.0fs · at %d B · digest %d' % (dict(sessions), len(skipped),
                                                                      report['seconds'], args.at, args.digest))
    print('%-8s %-10s %8s %7s %12s %12s %6s %16s %16s %6s' % ('host', 'kind', 'results', 'big', 'bytes', 'saved', 'saved%',
                                                            're-read bytes', 're-read saved', 'rr%'))
    for (host, kind), row in sorted(table.items(), key=lambda kv: (kv[0][0], -kv[1]['bytes'])):
        print('%-8s %-10s %8d %7d %12d %12d %5.1f%% %16d %16d %5.1f%%' % (
            host, kind, row['results'], row['big'], row['bytes'], row['saved'],
            100.0 * row['saved'] / row['bytes'] if row['bytes'] else 0, row['reread'], row['reread_saved'],
            100.0 * row['reread_saved'] / row['reread'] if row['reread'] else 0))
    for host, row in totals.items():
        print('%-8s %-10s %8d %7d %12d %12d %5.1f%% %16d %16d %5.1f%%' % (
            host, 'ALL', row['results'], row['big'], row['bytes'], row['saved'],
            100.0 * row['saved'] / row['bytes'] if row['bytes'] else 0, row['reread'], row['reread_saved'],
            100.0 * row['reread_saved'] / row['reread'] if row['reread'] else 0))
    print('\nCode Mode by what the script did (the hook stays out; put = piping each large outside fetch through '
          '`lean put`):')
    print('%-16s %-14s %8s %7s %12s %16s %16s %6s' % ('host', 'script', 'results', 'big', 'bytes', 're-read bytes',
                                                     'put re-read saved', 'of all'))
    for (host, kind), row in sorted(table.items(), key=lambda kv: (kv[0][0], -kv[1]['bytes'])):
        if not kind.startswith('cm-'):
            continue
        whole = totals[host]['reread'] or 1
        print('%-16s %-14s %8d %7d %12d %16d %16d %5.1f%%' % (host, kind, row['results'], row['big'], row['bytes'],
                                                             row['reread'], row['put_reread_saved'],
                                                             100.0 * row['put_reread_saved'] / whole))
    print('\ntop outside sources by re-read bytes saved:')
    for item in report['top_tools'][:15]:
        print('  %-7s %-58s results %5d big %4d bytes %11d saved %11d re-read saved %13d' % (
            item['host'], item['tool'][:58], item['results'], item['big'], item['bytes'], item['saved'],
            item['reread_saved']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
