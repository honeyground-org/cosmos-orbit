"""Natural-language tasks, durable feedback and an optional serial worker."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import time

from .engine import Engine
from .context import limit_for
from .providers import doctor
from .store import Store, now
from .workspace import verify
from . import failures


def show(task):
    data = task['data']
    return {'id': task['id'], 'status': task['status'], 'revision': task['revision'],
            'provider': task['provider'], 'workspace': task['workspace'],
            'request': task['prompt'], 'contract': data['contract'],
            'development': data.get('development'), 'memory': data.get('memory'),
            'runtime_version': data.get('runtime_version', 2), 'goal': data.get('goal'),
            'done': data.get('done'), 'done_fixed': data.get('done_fixed'), 'turns': data.get('turns'),
            'max_turns': data.get('max_turns'), 'verdicts': data.get('verdicts'), 'resumes': data.get('resumes'),
            'reason_code': data.get('reason_code'),
            'mode': data.get('mode', 'managed'), 'host': data.get('host'),
            'done_evidence': data.get('done_evidence'), 'prompts': data.get('prompts'), 'briefs': data.get('briefs'),
            'verification_pending': data.get('verification_pending', False),
            'done_rev': data.get('done_rev'), 'done_history': data.get('done_history'),
            'done_closed': data.get('done_closed'), 'objective': data.get('objective'),
            'requirements_pending': data.get('requirements_pending'),
            'retry_at': data.get('retry_at'), 'active_call': data.get('active_call'),
            'recoverable': data.get('recoverable', False),
            'presentation': data.get('presentation'), 'execution_plan': data.get('execution_plan'),
            'objective_progress': data.get('objective_progress'), 'evaluation': data.get('evaluation'),
            'attempts': data['attempt'], 'evidence': data['evidence'],
            'reason': failures.describe(data), 'failure': failures.details(data), 'feedback': data['feedback'],
            'sessions': data['sessions'], 'context': data.get('context_measurements', {}),
            'context_limits': {key: limit_for(data, key, data.get('peers', {}).get(key[5:], {}).get('provider')
                                             if key.startswith('peer:') else key.split(':')[0])
                               for key in set(data['sessions']) | set(data.get('handoffs', {}))},
            'handoffs': data.get('handoff_counts', {}), 'imported_handoff': data.get('imported_handoff'), 'updated': task['updated']}



def _read_route_key(name, clipboard=False):
    """The key for `route key NAME`: from the clipboard, a pipe, or typed without echo. Never printed."""
    import subprocess
    if clipboard:
        try:
            return subprocess.run(['pbpaste'], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            raise ValueError('the clipboard cannot be read here (pbpaste); pipe the key in or type it')
    if not sys.stdin.isatty():
        return sys.stdin.read()
    import getpass
    return getpass.getpass('Key for route %s (not shown): ' % name)



def _voice_prompt(store, payload, host):
    """Before Orbit's own prompt hook: new input stops what this session was reading aloud, and a prompt that only
    asks to move to another session moves there and goes no further (voice.py, go.py). Only from the host's hook
    process, so nothing in-process (a test calling attach.handle) speaks or moves a screen. Never raises."""
    from .attach import hook_log
    try:
        from .voice import hook_prompt
        hook_prompt(store, payload)
    except Exception as error:  # noqa: BLE001 - never at the cost of the hook
        hook_log(store, 'voice stop skipped: ' + repr(error)[:200])
    try:
        from . import voice
        said = voice.on_prompt(store, payload)          # "올빗 음성 꺼/켜/자동": Orbit's voice switch, nothing else
        if said:
            return said
    except Exception as error:  # noqa: BLE001
        hook_log(store, 'voice switch skipped: ' + repr(error)[:200])
    try:
        from . import codex_voice, voice
        session = payload.get('session_id')

        def answer(text):                               # asked aloud, answered aloud (unless Orbit's voice is off)
            return voice.announce(store, text, session,
                                  force=voice.effective(store, session, cwd=payload.get('cwd'))['setting'] != 'off')
        said = codex_voice.on_prompt(store, payload, host, speak=answer)   # "코덱스 멈춰": Codex's voice conversation
        if said:
            said.pop('codex_voice', None)
            return said
    except Exception as error:  # noqa: BLE001
        hook_log(store, 'codex voice skipped: ' + repr(error)[:200])
    try:
        from . import go, voice
        session = payload.get('session_id')
        return go.on_prompt(store, payload, host, speak=lambda text: voice.announce(store, text, session))
    except Exception as error:  # noqa: BLE001
        hook_log(store, 'move skipped: ' + repr(error)[:200])
        return None


def _voice_stop(store, payload, host, output):
    """After Orbit's own Stop hook: the turn's answer read aloud when Orbit let the turn end (voice.py)."""
    from .attach import hook_log
    try:
        from .voice import hook_stop
        hook_stop(store, payload, host, output)
    except Exception as error:  # noqa: BLE001 - never at the cost of the hook
        hook_log(store, 'voice skipped: ' + repr(error)[:200])

def _voice_failure(store, payload, host):
    """After Orbit's own StopFailure hook: "<session> 세션이 오류로 멈췄어요", wherever you are looking (voice.py)."""
    from .attach import hook_log
    try:
        from .voice import hook_failure
        hook_failure(store, payload, host)
    except Exception as error:  # noqa: BLE001 - never at the cost of the hook
        hook_log(store, 'voice skipped: ' + repr(error)[:200])


def main(argv=None):
    parser = argparse.ArgumentParser(prog='cosmos-orbit', description='Keep a native CLI task on goal, recover interruptions and verify its conclusion')
    parser.add_argument('--home', help='Private task store')
    sub = parser.add_subparsers(dest='command')
    for name in ('commands', 'doctor'):
        sub.add_parser(name)
    list_cmd = sub.add_parser('list', help='Tasks, newest first; --closed: the closed tasks you can continue')
    list_cmd.add_argument('--closed', action='store_true', help='Closed tasks: goal, when and why it closed, last checkpoint')
    list_cmd.add_argument('--workspace', help='Only this folder (with --closed)')
    sessions_cmd = sub.add_parser('sessions', help='After a restart: the sessions that never ended, when each last worked, '
                                                    'and the command that resumes it')
    sessions_cmd.add_argument('--days', type=int, default=7, help='Only sessions active in the last N days (0: all; default 7)')
    sessions_cmd.add_argument('--followed', action='store_true', help='Also sessions a newer session replaced in the same pane')
    sessions_cmd.add_argument('--json', action='store_true')
    sessions_cmd.add_argument('--idle', action='store_true', help='Which live sessions the idle close would close now, '
                              'and why the others stay (nothing is closed)')
    sessions_cmd.add_argument('--keep', metavar='SESSION', help='Never close this session for being idle')
    sessions_cmd.add_argument('--unkeep', metavar='SESSION', help='Let the idle close consider this session again')
    here_cmd = sub.add_parser('here', help='After a restart: the session the restart cut off in this terminal pane '
                                            '(cmux, tmux) and the command that takes it up there; exit 1 when none')
    here_cmd.add_argument('--host', choices=('claude', 'codex'), help='Only a session of this host')
    here_cmd.add_argument('--pane', help='Look up this pane (default: the one this runs in)')
    here_cmd.add_argument('--json', action='store_true')
    here_cmd.add_argument('--shell', action='store_true', help='Four lines for the shell function: session, folder, '
                          'what it was doing, the question')
    shell_cmd = sub.add_parser('shell-init', help="Print the shell function that makes `claude` / `codex` ask to take up "
                                                  "the session the restart cut off in the pane; --install adds it to "
                                                  "the shell's startup file")
    shell_cmd.add_argument('shell', nargs='?', choices=('zsh', 'bash'))
    shell_cmd.add_argument('--install', action='store_true', help='Write it under the Orbit home and source it from '
                           '~/.zshrc or ~/.bashrc (the old file is kept beside it)')
    shell_cmd.add_argument('--uninstall', action='store_true', help='Remove that block from the startup file')
    voice_cmd = sub.add_parser('voice', help='Orbit\'s voice: events said aloud (done, waiting for you, stopped by an '
                                              'error, a move); what you hear, not what you say. on | off | auto (built in: while Claude Code\'s /voice is '
                                              'on) | reset | status | stop | say TEXT | engines | install NAME | use NAME '
                                              '| remove NAME | claude [hold|tap|on|off] [--session [ID] | --global] '
                                              '[--voice NAME] [--sentences N] [--allow-remote]. "claude tap|hold|off|on" '
                                              'sets Claude Code\'s own /voice (what you say) as "/voice tap|hold|off" '
                                              'does, also said as "보이스 탭으로", "보이스 홀드로", "클로드 보이스 꺼". '
                                              '"listen auto|hold|listen|continuous|pinned|walkie" sets how Orbit\'s own listening '
                                              'is called by the shortcut (auto, built in: a tap listens once, held '
                                              'listens while held, two taps start the conversation; also said: '
                                              '"올빗 듣기 홀드로"); "hotkey on [--key K]|off|status" the shortcut that '
                                              'calls it (macOS)')
    voice_cmd.add_argument('action', nargs='?', choices=('on', 'off', 'auto', 'reset', 'status', 'stop', 'say', 'engines',
                                                         'install', 'use', 'remove', 'claude', 'listen', 'hotkey', 'voices', 'try'))
    voice_cmd.add_argument('text', nargs='?', help='say: the words to read now; install, use, remove: the engine; '
                           'claude: hold, tap, on or off (none: how Claude Code\'s /voice is set); listen: auto, hold, '
                           'listen or continuous; hotkey: on, off, status (run: the login item itself); try: the voices to hear, by number or '
                           'name ("3", "2 7"; none: all, see voices)')
    voice_cmd.add_argument('--key', help='hotkey on: the shortcut, keys joined by + (built in option+space)')
    voice_cmd.add_argument('--allow-remote', action='store_true', help='install or use an engine that sends what it '
                           'reads out of this machine (edge)')
    voice_cmd.add_argument('--session', nargs='?', const='', default=None, metavar='ID',
                           help='this session (default) or the one named; stop: only its speech')
    voice_cmd.add_argument('--global', dest='global_default', action='store_true', help='every session (<home>/settings.json)')
    voice_cmd.add_argument('--voice', dest='voice_name', help='the voice to read with, for the engine that reads now '
                           '(global; supertonic: F1-F5, M1-M5, built in F1; say: a macOS voice, built in Yuna for '
                           'Korean; "" goes back to the built-in one); say: this line only')
    voice_cmd.add_argument('--sentences', type=int, help='how many sentences of an answer are read (global; built in 3)')
    listen_cmd = sub.add_parser('listen', help='Orbit\'s own listening, once: record from the microphone until you '
                                               'stop (hold: Enter here, or let go of the shortcut; listen: the words '
                                               'end), write it down on this Mac (cosmos-orbit voice install whisper), '
                                               'then move to the session named or send it to the Claude Code or Codex '
                                               'pane the keyboard is in, and say what was done')
    listen_cmd.add_argument('--how', choices=('hold', 'listen', 'continuous', 'pinned', 'walkie'), help='built in: cosmos-orbit voice '
                            'listen (auto is listen here: there is no press to time); walkie: hold to talk; pinned: keep the starting session; continuous: follow selection until stopped '
                            '(Enter, --stop, or say "그만 들어")')
    listen_cmd.add_argument('--stop', action='store_true', help='end every listening now (a continuous one too)')
    listen_cmd.add_argument('--english', action='store_true', help='written down as English (built in: Korean)')
    listen_cmd.add_argument('--from-hotkey', action='store_true', help=argparse.SUPPRESS)
    go_cmd = sub.add_parser('go', help='Move the screen and the keyboard to the cmux session named (a workspace name, its '
                                          'number from the top, a pane title, "옆 칸", "다음"); without a name: what can be named')
    go_cmd.add_argument('name', nargs='*')
    continue_cmd = sub.add_parser('continue', help='Take a closed (or verified) task back: this session works on it again, '
                                                    'or, from a plain shell, the next new session in its folder')
    continue_cmd.add_argument('id')
    continue_cmd.add_argument('--session', help='The session that takes it (default: the Claude Code or Codex session this runs in)')
    start = sub.add_parser('start', help='Start a native task in an isolated Git clone')
    start.add_argument('prompt', nargs='?')
    start.add_argument('--workspace', default='.')
    start.add_argument('--provider', choices=('codex', 'claude'))
    start.add_argument('--check', action='append', default=[], metavar='ARGV_JSON')
    start.add_argument('--done', action='append')
    start.add_argument('--queue', action='store_true')
    start.add_argument('--public-web', action='store_true')
    start.add_argument('--development', action='store_true', help=argparse.SUPPRESS)
    start.add_argument('--simplified', action='store_true', help=argparse.SUPPRESS)
    start.add_argument('--memory', choices=('off', 'native', 'brain', 'both'), default='off')
    start.add_argument('--native-memory-dir', action='append', default=[])
    start.add_argument('--remember', action='store_true')
    start.add_argument('--project-id')
    handoff = start.add_mutually_exclusive_group()
    handoff.add_argument('--handoff-file')
    handoff.add_argument('--handoff-text')
    resume = sub.add_parser('resume', help='Resume a paused task or recover its saved execution')
    resume.add_argument('id')
    feedback = sub.add_parser('feedback', help='Add a correction to the original goal')
    feedback.add_argument('id')
    feedback.add_argument('text')
    feedback.add_argument('--provider', choices=('codex', 'claude'))
    feedback.add_argument('--done', action='append')
    feedback.add_argument('--queue', action='store_true')
    for command in (start, resume, feedback):
        command.add_argument('--model')
        command.add_argument('--max-turns', type=int)
        command.add_argument('--context-budget', type=int, help='Mid-task handoff point in tokens (default: cosmos-orbit context); never stops a task')
    for name in ('status', 'events', 'pause', 'verify', 'messages'):
        sub.add_parser(name).add_argument('id')
    handoff_cmd = sub.add_parser('handoff', help='Preserve goal, corrections, evidence and verdicts; --write renders the ledger as Markdown')
    handoff_cmd.add_argument('id')
    handoff_cmd.add_argument('--write', metavar='PATH')
    # Attach Orbit to the user's own CLI session: settings, host hooks and the ledger commands the executor calls.
    for name, text in (('on', 'Turn Orbit on for this project (or --global default)'), ('off', 'Turn Orbit off for this project (or --global default)')):
        switch_cmd = sub.add_parser(name, help=text)
        switch_cmd.add_argument('path', nargs='?')
        switch_cmd.add_argument('--global', dest='global_default', action='store_true')
    sub.add_parser('settings', help='Hook installation, default and per-project switches').add_argument('path', nargs='?')
    hooks_cmd = sub.add_parser('hooks', help='install | uninstall | status the hooks (SessionStart/UserPromptSubmit/Stop/PreCompact/'
                                             'PreToolUse on Bash, and SessionEnd/StopFailure for Claude Code) in Claude Code and Codex')
    hooks_cmd.add_argument('action', choices=('install', 'uninstall', 'status'))
    hooks_cmd.add_argument('--host', action='append', choices=('claude', 'codex'))
    service_cmd = sub.add_parser('service', help='install | uninstall | status: start Orbit again at login (the dashboard, '
                                                 'kept running, and one recovery pass) with macOS launchd or Linux systemd --user')
    service_cmd.add_argument('action', choices=('install', 'uninstall', 'status'))
    service_cmd.add_argument('--port', type=int, help='Dashboard port (default: the registered one, else 55050)')
    service_cmd.add_argument('--lang', choices=('en', 'ja', 'de', 'es', 'fr', 'ko'),
                             help='Dashboard language (default: the registered one, else en)')
    service_cmd.add_argument('--if-installed', action='store_true',
                             help='Install only over an existing registration (install.sh keeps it current)')
    attach_cmd = sub.add_parser('attach', help='Create the ledger for a request in your current checkout (no clone, no model call)')
    attach_cmd.add_argument('prompt', nargs='?')
    attach_cmd.add_argument('--workspace', default='.')
    attach_cmd.add_argument('--host', choices=('codex', 'claude'))
    attach_cmd.add_argument('--check', action='append', default=[], metavar='ARGV_JSON')
    attach_cmd.add_argument('--done', action='append')
    attach_cmd.add_argument('--max-turns', type=int, default=8)
    done_cmd = sub.add_parser('done', help='Write a revision of the result goals (D items) and verification goals (fixed checks)')
    done_cmd.add_argument('id')
    done_cmd.add_argument('text', nargs='*')
    done_cmd.add_argument('--add', action='store_true', help='Append to the current items instead of replacing them')
    done_cmd.add_argument('--keep', action='store_true', help='Confirm the current items still cover the changed request (a bare flag: '
                          'the reason goes to --because; text after --keep is refused)')
    done_cmd.add_argument('--rewrite', action='store_true', help='Really replace the whole list (needed when a rewrite would '
                          'supersede more than %d open items)' % 3)
    done_cmd.add_argument('--check', dest='checks', action='append', default=[], metavar='ARGV_JSON',
                          help='Add a fixed verification command (append-only; existing checks never change)')
    done_cmd.add_argument('--user', action='store_true', help='Record as fixed by the user')
    done_cmd.add_argument('--drop', action='append', default=[], metavar='ID',
                          help='Withdraw an open item the user no longer wants (only while the user\'s change is pending; reviewed)')
    done_cmd.add_argument('--replace', nargs=2, action='append', default=[], metavar=('ID', 'TEXT'),
                          help='Supersede an open item by a new one with a new ID (reviewed)')
    done_cmd.add_argument('--goal', metavar='TEXT', help='Set the current objective in one line (only while the user\'s change is pending)')
    done_cmd.add_argument('--because', metavar='TEXT', help='Why the list changed (the user\'s words are recorded by Orbit)')
    evidence_cmd = sub.add_parser('evidence', help='Record evidence for one completion item: a note, a command actually run, or a file fingerprint')
    evidence_cmd.add_argument('id')
    evidence_cmd.add_argument('item')
    evidence_cmd.add_argument('--note')
    evidence_cmd.add_argument('--command', dest='argv_json', metavar='ARGV_JSON')
    evidence_cmd.add_argument('--file')
    evidence_cmd.add_argument('--cwd', help='run --command in this folder (default: the task workspace)')
    claim_cmd = sub.add_parser('claim', help='Claim completion (fixed checks run now; one independent review follows) or report remaining work')
    claim_cmd.add_argument('id')
    claim_cmd.add_argument('--summary', default='')
    claim_cmd.add_argument('--remaining', action='append', default=[])
    claim_cmd.add_argument('--question', default='')
    claim_cmd.add_argument('--blocks', nargs='+', metavar='D', help='With --question: the D items that need the answer '
                           '(the others go on while the user is told), or all')
    claim_cmd.add_argument('--wait', action='store_true', help='Run the independent review now instead of in the background worker')
    claim_cmd.add_argument('--keep', metavar='WHY', help='The request changed but the items still cover it: say why; the list is '
                                                          'confirmed and the claim made in one step')
    claim_cmd.add_argument('--concept', action='append', default=[], metavar="'NAME | PLAIN | WHERE | IMPACT'",
                           help='Background the user may need at this stop (up to 5): shown as one line; a card on request')
    claim_cmd.add_argument('--add', action='append', default=[], metavar='TEXT',
                           help='Add a result goal the changed request needs, then claim (repeatable)')
    asks_cmd = sub.add_parser('asks', help='Every question waiting for your answer, across sessions: where, since when, '
                              'what it holds, and whether the rest goes on meanwhile')
    asks_cmd.add_argument('--json', action='store_true')
    follow_cmd = sub.add_parser('followup', help='Background cards of a stop: list, show one, hide/restore a concept, set the mode')
    follow_cmd.add_argument('n', nargs='?', type=int, help='Show card N')
    follow_cmd.add_argument('--task', help='Task ID (default: the task attached to this checkout)')
    follow_cmd.add_argument('--mode', choices=('off', 'auto', 'always'), help='off · auto (default) · always')
    follow_cmd.add_argument('--here', action='store_true', help='With --mode: this task only')
    follow_cmd.add_argument('--known', type=int, metavar='N', help='Hide the basics of card N\'s concept (auto mode)')
    follow_cmd.add_argument('--restore', metavar='N_OR_NAME', help='Show a hidden concept again')
    brief_cmd = sub.add_parser('brief', help='Print the brief the hooks inject (current checkout or a task ID)')
    brief_cmd.add_argument('id', nargs='?')
    detach_cmd = sub.add_parser('detach', help='Close the current attached task without verification; the ledger stays')
    detach_cmd.add_argument('id', nargs='?')
    detach_cmd.add_argument('--workspace', default='.')
    claim_cmd2 = sub.add_parser('handoff-claim', help="For Orbit's Claude Code mod: take this session's automatic handoff "
                                                       '(it clears and submits; nothing is typed), or --hello once per session')
    claim_cmd2.add_argument('--session', required=True)
    claim_cmd2.add_argument('--hello', action='store_true', help='Say the mod is loaded in this session')
    claim_cmd2.add_argument('--typing', action='store_true', help='Say the user has a draft in the input as a prompt they did '
                                                                  'not send arrives: no handoff starts on it')
    claim_cmd2.add_argument('--speaking', action='store_true', help='Whether the user is speaking into this session now: the mod '
                                                                    'writes nothing into the input then')
    claim_cmd2.add_argument('--still', action='store_true', help='Say the draft in the input has stood unchanged for two minutes: '
                                                                 'start the handoff that waits for it, if one does')
    claim_cmd2.add_argument('--release', metavar='REASON', help='A turn began before the /clear: end the handoff this session '
                                                                 'took and get back what it held, for that turn')
    claim_cmd2.add_argument('--inflight', metavar='TEXT', help='A notification or a teammate message that was about to start a '
                                                                'turn in this session while it is handed off: carry it along')
    claim_cmd2.add_argument('--taken-over', metavar='TASK', help='Whether a fresh session took TASK over (exit 0) or not yet (exit 1)')
    claim_cmd2.add_argument('--failed', metavar='REASON', help='The handoff this session took did not take effect: record '
                                                               'why (Orbit tries again at the next stop)')
    move_cmd = sub.add_parser('move-session', help="Move a session's requests off a task it was bound to by mistake onto "
                                                    'its own new task (shows the plan; --apply does it)')
    move_cmd.add_argument('session')
    move_cmd.add_argument('--since', help='Only requests from this ISO time on (UTC, as the ledger records them)')
    move_cmd.add_argument('--also', action='append', default=[], help='Another session whose requests move too (e.g. the one before a /clear)')
    move_cmd.add_argument('--apply', action='store_true', help='Do it; without this only the plan is printed')
    sub.add_parser('lessons', help='Corrections repeated across tasks (guard-rule candidates)').add_argument('--min', type=int, default=2)
    evolve_cmd = sub.add_parser('evolve', help='Self-evolution: local learning, and (maintainers) repeated defects fixed behind gates')
    evolve_cmd.add_argument('--reset-learned', action='store_true', help='Forget the locally learned prompt endings')
    evolve_cmd.add_argument('--mode', choices=('local', 'propose', 'merge'), help='local (default) · propose: gated fix kept as a local branch · merge: gated fix pushed and installed')
    evolve_cmd.add_argument('--repo', help='A clone of the upstream repository for propose and merge')
    evolve_cmd.add_argument('--run', action='store_true', help='Run one evolution attempt now')
    evolve_cmd.add_argument('--candidate', help='The candidate key to attempt (default: the most frequent due one)')
    supervision_cmd = sub.add_parser('supervision', help='Show or set unfinished-task terminal continuation: auto | tell; does not change context handoff')
    supervision_cmd.add_argument('value', nargs='?', choices=('auto', 'tell'))
    patrol_cmd = sub.add_parser('patrol', help="Orbit's round: tell questions waiting for you, send idle unfinished sessions back (the dashboard runs it every minute)")
    patrol_cmd.add_argument('--once', action='store_true', help='One round now, then print what it looked at')
    machine_cmd = sub.add_parser('machine', help="This machine's room: memory, pressure and disk now, who holds the memory "
                                                 '(and who held it before the last restart), what each heavy command '
                                                 'took here, what runs, recent grants and refusals; free lists what can be '
                                                 'stopped to give memory back, free ID … stops the ones named; on | off '
                                                 'switches the wait before a heavy command and the memory notice (built in: on)')
    machine_cmd.add_argument('value', nargs='?', choices=('on', 'off', 'free'))
    machine_cmd.add_argument('ids', nargs='*', metavar='ID', help='With free: the entries of its list to stop')
    wake_cmd =sub.add_parser('wake', help='Another session sent a message: wake the receiving session (types one line when its input is empty)')
    wake_cmd.add_argument('--session', action='append', default=[], help='The receiving session ID (repeatable)')
    wake_cmd.add_argument('--surface', action='append', default=[], help='The receiving cmux surface or tmux pane (repeatable)')
    wake_cmd.add_argument('--from', dest='sender', default='', help='Who sent the message (shown in notifications)')
    wake_cmd.add_argument('--when-busy', choices=('wait', 'skip'), default='wait',
                          help='wait (default): wake it after the current turn · skip: the channel delivers during a turn')
    wake_cmd.add_argument('--check', action='store_true', help='Only report what each receiving screen shows; type nothing')
    checkpoint_cmd = sub.add_parser('checkpoint', help='Record the next step and working notes so a fresh session can continue')
    checkpoint_cmd.add_argument('id')
    checkpoint_cmd.add_argument('--next', dest='next_step', required=True)
    checkpoint_cmd.add_argument('--notes', default='')
    checkpoint_cmd.add_argument('--file', dest='files', action='append', default=[])
    checkpoint_cmd.add_argument('--now', dest='now_text', default='', help='Handoff summary: the current goal, what remains, the next step')
    checkpoint_cmd.add_argument('--keep', action='append', default=[], help='Handoff summary: a decision, rule or constraint that still holds (repeat)')
    checkpoint_cmd.add_argument('--shift', dest='shifts', action='append', default=[], help='Handoff summary: a subject change — when, from what to what (repeat)')
    checkpoint_cmd.add_argument('--retire', action='append', default=[], help='Handoff summary: a previous keep item (K2) that no longer holds')
    context_cmd = sub.add_parser('context', help='Show or set the mid-task handoff point: 350k | on | off | reset [PATH] [--global | --host claude|codex] · '
                                                 'auto | tell (who types /clear) · background on|off (the Claude Code mod) · '
                                                 'midturn on|off|block|reset (the notice at tool calls past the point) · '
                                                 'ceiling 1.5x|450k|off|reset (past it no gate defers the handoff) · '
                                                 'title keep|off|reset (the fresh session keeps the name), each '
                                                 'for this session (default) or --global · '
                                                 'teammates 300k|off|reset (the point for Claude Code subagents; '
                                                 'built in: the handoff point) · '
                                                 'subagents 5|off|reset (at most this many at once per Claude Code '
                                                 'session; built in: 5) · '
                                                 'idle-close 3d|on|off|reset (close sessions with no prompt for that '
                                                 'long; built in: on, 3 days) · '
                                                 'stored in <home>/settings.json, editable by hand')
    context_cmd.add_argument('value', nargs='?')
    context_cmd.add_argument('path', nargs='?')
    context_cmd.add_argument('--global', dest='global_default', action='store_true')
    context_cmd.add_argument('--session', nargs='?', const='', default=None, metavar='ID',
                             help='midturn, ceiling, title: this session (default when one is found here) or the session ID given')
    context_cmd.add_argument('--host', choices=('claude', 'codex'), default=None,
                             help='the point for every session of one host (built in: claude 300k, codex 250k; Claude Code is capped at 300k, Codex at 80%% of its window)')
    hook_cmd = sub.add_parser('hook', help=argparse.SUPPRESS)
    hook_cmd.add_argument('event', choices=('session-start', 'prompt', 'stop', 'pre-compact', 'session-end', 'stop-failure',
                                            'pre-tool', 'post-tool'))
    hook_cmd.add_argument('--host', choices=('claude', 'codex'), default='claude')
    offload_cmd = sub.add_parser('offload', help='Run a test suite outside the conversation (run -- ARGV | run --shell CMD: '
                                                 'a short summary back, the full log on disk, no model) and the hook that '
                                                 'steers a large conversation there: on | off | advise | block | reset, '
                                                 '--model NAME [--host H], --at 150k, each for this session (default) '
                                                 'or --global; without a value: what applies here')
    offload_cmd.add_argument('action', nargs='?', choices=('on', 'off', 'advise', 'block', 'reset', 'run', 'status'))
    offload_cmd.add_argument('--session', nargs='?', const='', default=None, metavar='ID',
                             help='this session (default when one is found here) or the session ID given')
    offload_cmd.add_argument('--global', dest='global_default', action='store_true', help='every session (<home>/settings.json)')
    offload_cmd.add_argument('--model', help='the model a subagent should use for interpreting results (none: no such advice)')
    offload_cmd.add_argument('--host', choices=('claude', 'codex'), help='whose model --model names (default: this session\'s host, else claude)')
    offload_cmd.add_argument('--at', help='the conversation size from which the hook speaks, e.g. 150k')
    offload_cmd.add_argument('--cwd', help='run: the folder to run in (default: here)')
    offload_cmd.add_argument('--timeout', type=float, help='run: stop the command after this many seconds (exit 124)')
    offload_cmd.add_argument('--label', help='run: a name for the log file and the summary')
    offload_cmd.add_argument('--shell', dest='shell_command', metavar='STRING', help='run: a shell pipeline instead of argv after --')
    lean_cmd = sub.add_parser('lean', help='Keep a large output from an outside source (MCP, WebFetch, network shell) '
                                           'outside the conversation: on | off | measure | reset for this session '
                                           '(default) or --global, --at 6k, --digest 2400; show REF [--grep RE | '
                                           '--lines A-B | --json PATH | --chunk N]; search WORDS [--ref REF]; stats; '
                                           'run -- ARGV; put [WORDS] (stdin or --file: an output a Code Mode script '
                                           'holds); without a value: what applies here')
    lean_cmd.add_argument('action', nargs='?', choices=('on', 'off', 'measure', 'reset', 'status', 'show', 'search',
                                                        'stats', 'run', 'put'))
    lean_cmd.add_argument('words', nargs='*', help='show: the REF · search: the words · put: what you look for in it')
    lean_cmd.add_argument('--file', help='put: read the output from this file instead of stdin')
    lean_cmd.add_argument('--for', dest='intent', help='put: the words you look for in it (they pick the parts shown)')
    lean_cmd.add_argument('--session', nargs='?', const='', default=None, metavar='ID',
                          help='this session (default when one is found here) or the session ID given')
    lean_cmd.add_argument('--global', dest='global_default', action='store_true', help='every session (<home>/settings.json)')
    lean_cmd.add_argument('--at', help='the output size from which Lean steps in, e.g. 6k')
    lean_cmd.add_argument('--digest', help='how much reaches the conversation instead, in characters, e.g. 2400')
    lean_cmd.add_argument('--grep', help='show: lines that match this regular expression')
    lean_cmd.add_argument('--context', type=int, default=0, help='show --grep: lines around each match')
    lean_cmd.add_argument('--lines', help='show: a line range, e.g. 120-180')
    lean_cmd.add_argument('--json', dest='json_path', metavar='PATH', help='show: values at a JSON path, e.g. items[*].title')
    lean_cmd.add_argument('--chunk', type=int, help='show: one chunk by number')
    lean_cmd.add_argument('--max', type=int, help='show: at most this many characters (default 12000)')
    lean_cmd.add_argument('--ref', help='search: only this output')
    lean_cmd.add_argument('--limit', type=int, default=5, help='search: at most this many chunks')
    lean_cmd.add_argument('--days', type=int, default=7, help='stats: this many days back')
    lean_cmd.add_argument('--cwd', help='run: the folder to run in')
    lean_cmd.add_argument('--timeout', type=float, help='run: stop after this many seconds (exit 124)')
    lean_cmd.add_argument('--label', help='run: a name for the output')
    lean_cmd.add_argument('--shell', dest='shell_command', metavar='STRING', help='run: a shell pipeline instead of argv after --')
    result = sub.add_parser('result')
    result.add_argument('id')
    result.add_argument('--file')
    result.add_argument('--title')
    result.add_argument('--summary')
    route_cmd = sub.add_parser('route', help='list | add | remove | run | on | off | key | mode: where a session can '
                                             'run when the one in use hits its usage limit (any Anthropic- or '
                                             'OpenAI-compatible service, on your own key), and the switches for all of '
                                             'it (mode on|off: whether a switch carries the permission mode)')
    route_cmd.add_argument('action', choices=('list', 'add', 'remove', 'run', 'on', 'off', 'key', 'mode'))
    route_cmd.add_argument('name', nargs='?')
    route_cmd.add_argument('--base-url', help='add: the endpoint, e.g. https://ollama.com (anthropic) or '
                                              'https://ollama.com/v1 (openai)')
    route_cmd.add_argument('--model', help='add: the model(s) the endpoint serves, comma separated, the first the '
                                           'default; run: the model to start on (any the service serves)')
    route_cmd.add_argument('--api', choices=('anthropic', 'openai'),
                           help='add: the protocol the service speaks: anthropic (runs Claude Code, the default) or '
                                'openai (runs Codex on an OpenAI Responses-compatible endpoint)')
    route_cmd.add_argument('--auth', choices=('bearer', 'x-api-key'),
                           help='add, anthropic: how the key is sent (bearer, the default, or x-api-key)')
    route_cmd.add_argument('--key', help='add: where the key is read when the route starts: env:VARIABLE or '
                                         'keychain:SERVICE (several, comma separated; default env:COSMOS_ORBIT_<NAME>_KEY,'
                                         'keychain:cosmos-orbit-<name>). Never stored by Orbit.')
    route_cmd.add_argument('--clipboard', action='store_true', help='key: take the key from the clipboard')
    route_cmd.add_argument('--remove', action='store_true', help='key: delete the key from your keychain')
    route_cmd.add_argument('--label', help='add: how the offer names it')
    route_cmd.add_argument('--until', help='add: the last day it is offered (YYYY-MM-DD), e.g. the end of a free period')
    route_cmd.add_argument('--carry', action='store_true', help='run: start on the carry line: the new session '
                                                                'continues the task or the context handed over')
    route_cmd.add_argument('--capsule', help='run: the context a switch carried (its id), given to the new session')
    route_cmd.add_argument('--code-mode', choices=('on', 'off'),
                           help='run: start Claude Code with Code Mode on or off (off adds --chrome)')
    route_cmd.add_argument('--from', dest='came_from', help='run: the route left, offered back once its limit resets')
    route_cmd.add_argument('--force', action='store_true', help='run: start a route past its last day anyway')
    route_cmd.add_argument('--json', action='store_true', help='list: as JSON')
    account_cmd = sub.add_parser('account', help='list | status | add | import | switch | on | off | priority | remove | auto | '
                                                 'threshold: your several Claude accounts, switched by changing Claude '
                                                 "Code's own sign-in (no proxy: Code Mode and Orbit keep working); by "
                                                 'itself at the threshold or the limit')
    account_cmd.add_argument('action', nargs='?', default='list',
                             choices=('list', 'status', 'add', 'import', 'switch', 'on', 'off', 'priority', 'remove',
                                      'auto', 'threshold'))
    account_cmd.add_argument('name', nargs='?', help='an account: its number in the list, its email, or the start of '
                                                     'its id; auto: on|off; threshold: a percentage')
    account_cmd.add_argument('value', nargs='?', help='priority: the number (lower is chosen first, default 100)')
    account_cmd.add_argument('--email', help='add: fill in this address on the sign-in page')
    account_cmd.add_argument('--teamclaude', nargs='?', const='', metavar='PATH',
                             help="import: the OAuth accounts of a teamclaude proxy's config "
                                  '(default ~/.config/teamclaude.json) instead of the current sign-in')
    account_cmd.add_argument('--refresh', action='store_true', help='list: read every account\'s usage now')
    account_cmd.add_argument('--json', action='store_true', help='list: as JSON (no tokens)')
    switch = sub.add_parser('switch')
    switch.add_argument('id')
    switch.add_argument('--provider', required=True, choices=('codex', 'claude'))
    switch.add_argument('--model')
    worker = sub.add_parser('worker', help='Run queued work and recover interrupted owned calls')
    worker.add_argument('--once', action='store_true')
    worker.add_argument('--background', action='store_true', help='Keep authorised work running after this terminal closes')
    worker.add_argument('--interval', type=float, default=3)
    worker.add_argument('--idle-exit', type=int, help='Exit after this many quiet seconds (transient worker for one pending review)')
    worker.add_argument('--when-calm', action='store_true',
                        help='First wait until the machine has settled after boot (the recovery pass at login)')
    watch = sub.add_parser('watch')
    watch.add_argument('--once', action='store_true')
    watch.add_argument('--task')
    watch.add_argument('--interval', type=float, default=2)
    watch.add_argument('--lang', choices=('en', 'ja', 'de', 'es', 'fr', 'ko'), default='en')
    dashboard = sub.add_parser('dashboard')
    dashboard.add_argument('--port', type=int, default=0)
    dashboard.add_argument('--no-open', action='store_true')
    dashboard.add_argument('--lang', choices=('en', 'ja', 'de', 'es', 'fr', 'ko'), default='en')
    config = sub.add_parser('config')
    config.add_argument('--provider', choices=('codex', 'claude'))
    config.add_argument('--brain-command')
    memory = sub.add_parser('memory')
    memory.add_argument('id')
    memory.add_argument('--flush', action='store_true')
    recover = sub.add_parser('recover', help='Preserve files and abandon a historical pending file proposal')
    recover.add_argument('id')
    recover.add_argument('--keep-current-files', required=True, action='store_true')
    argv = list(sys.argv[1:] if argv is None else argv)
    passthrough = []
    if '--' in argv and any(word in ('route', 'offload', 'lean') for word in argv[:argv.index('--')]):
        # `route run NAME -- ARGS`: ARGS go to the host program as they are · `offload run -- ARGV`: the command to run
        cut = argv.index('--')
        argv, passthrough = argv[:cut], argv[cut + 1:]
    try:
        args, extra = parser.parse_known_args(argv)
        if extra:
            # `done ID --add "D3 ..."` is the order the brief shows: argparse has already closed `text` when it meets
            # --add, so item texts after an option arrive here. They are items; anything else is still an error.
            if getattr(args, 'command', None) == 'done' and not any(e.startswith('-') for e in extra):
                args.text = list(args.text or []) + extra
            else:
                parser.error('unrecognized arguments: ' + ' '.join(extra))
    except SystemExit as exit_:
        raw = list(sys.argv[1:] if argv is None else argv)
        if exit_.code not in (0, None) and 'hook' in raw:
            # A hook the CLI rejects fails in the host with only a usage line; record it so it can be seen and fixed.
            home = raw[raw.index('--home') + 1] if '--home' in raw[:-1] else os.environ.get('HARNESS_HOME', '~/.local/share/local-harness')
            try:
                log = Path(home).expanduser() / 'hooks.log'
                with log.open('a', encoding='utf-8') as handle:
                    handle.write(now() + ' hook usage error: ' + ' '.join(a for a in raw if not a.startswith('/'))[:300] + '\n')
            except OSError:
                pass
        raise
    if args.command is None:
        from .launcher import launch
        return launch(args.home)
    if args.command == 'commands':
        from .commands import terminal_guide
        print(terminal_guide())
        return 0
    if args.command == 'doctor':
        print(json.dumps(doctor(), indent=2))
        return 0
    if args.command == 'hook' and args.event == 'pre-tool':
        # Every shell call runs this: decided before the store is opened, silent unless it matters (offload.py).
        from .offload import pre_tool_main
        return pre_tool_main(args.home, args.host)
    if args.command == 'hook' and args.event == 'post-tool':
        # Every matched call runs this: silent unless a large outside output is shortened (lean.py).
        from .lean import post_tool_main
        return post_tool_main(args.home, args.host)
    if args.command == 'lean' and args.action in ('show', 'search'):
        # Reading a kept output back needs no Orbit store: only the lean index.
        from . import lean
        home = Path(args.home or os.environ.get('HARNESS_HOME', '~/.local/share/local-harness')).expanduser()
        try:
            if args.action == 'show':
                if len(args.words) != 1:
                    raise ValueError('lean show takes one REF, such as L3f9a2c1')
                print(lean.show(home, args.words[0], args.grep, args.lines, args.json_path, args.chunk,
                                args.max or lean.SHOW_CHARS, args.context))
            else:
                print(lean.search(home, ' '.join(args.words), args.ref, args.limit))
        except Exception as error:  # noqa: BLE001 - a bad REF, range or pattern is the user's to fix: say which
            if not isinstance(error, ValueError) and type(error).__name__ != 'error':
                raise
            print('error: ' + str(error), file=sys.stderr)
            return 2
        return 0
    store = Store(args.home)
    if args.command == 'hook':
        # Host hook: stdin carries the event JSON; stdout carries one JSON object or nothing. Exit 0 always.
        from . import attach
        try:
            raw = sys.stdin.read(400000) if not sys.stdin.isatty() else ''
            payload = json.loads(raw) if raw.strip() else {}
            if not isinstance(payload, dict):
                payload = {}
        except ValueError:
            payload = {}
        try:
            try:
                from .go import remember_access
                remember_access(store.home)             # this pane's pass to cmux, for Orbit's listening outside it
            except Exception:  # noqa: BLE001 - never in a hook's way
                pass
            output = None
            if args.event == 'prompt':
                output = _voice_prompt(store, payload, args.host)
            if output is None:
                output = attach.handle(store, args.event, payload, args.host)
            if output:
                print(json.dumps(output, ensure_ascii=False))
            if args.event == 'stop':
                sys.stdout.flush()
                _voice_stop(store, payload, args.host, output)
            elif args.event == 'stop-failure':
                _voice_failure(store, payload, args.host)
        finally:
            store.close()
        return 0
    engine = Engine(store, notify=lambda phase, task_id: print(task_id + ' ' + phase, file=sys.stderr, flush=True))
    options = {key: getattr(args, key, None) for key in ('model', 'max_turns', 'context_budget', 'done')}
    def run_owned(task_id):
        try:
            return engine.run(task_id)
        except RuntimeError as error:
            if 'owns this task' not in str(error):
                raise
            from .recovery import ensure_worker
            ensure_worker(store)
            return store.get(task_id)
    try:
        if args.command == 'start':
            from .development import create
            from .simple_loop import completion_items
            completion_items(args.done or [], [], 'user')
            limit = args.max_turns if args.max_turns is not None else 8
            if not 1 <= limit <= 100:
                raise ValueError('max-turns must be between 1 and 100')
            if args.context_budget is not None and args.context_budget < 1000:
                raise ValueError('The advisory context threshold must be at least 1000 tokens')
            prompt = sys.stdin.read(24001) if args.prompt == '-' else args.prompt
            imported = None
            if args.handoff_file is not None or args.handoff_text is not None:
                from .intake import read_handoff, import_request
                text = read_handoff(args.handoff_file) if args.handoff_file is not None else args.handoff_text
                prompt, imported = import_request(prompt, text, args.handoff_file or 'pasted text')
            if not prompt or not prompt.strip() or len(prompt) > 24000:
                raise ValueError('Supply a request of 1–24000 characters')
            provider = args.provider or store.preference('provider')
            if provider is None:
                installed = [name for name in ('codex', 'claude') if shutil.which(name)]
                if len(installed) != 1:
                    raise ValueError('Choose --provider codex|claude')
                provider = installed[0]
            from .memory import configure
            memory_config = {'workspace': str(Path(args.workspace).expanduser().resolve()), 'data': {}}
            configure(store, memory_config, args.memory, directories=args.native_memory_dir,
                      remember=args.remember, project=args.project_id)
            task = create(store, args.workspace, provider, prompt, args.check, args.done, limit)
            from .continuity import resolve_threshold
            handoff_at = args.context_budget
            if handoff_at is None:
                handoff_at = resolve_threshold(store, memory_config['workspace'], provider)[0] or None
            task['data']['options'] = {'model': args.model, 'public_web': args.public_web,
                                      'context_budget': handoff_at, 'auto_handoff': bool(handoff_at)}
            task['data']['memory'] = memory_config['data']['memory']
            if imported:
                task['data']['imported_handoff'] = imported
            store.save(task, 'received', 'options_recorded', task['data']['options'])
            print('task ' + task['id'], file=sys.stderr, flush=True)
            result = show(task if args.queue else run_owned(task['id']))
        elif args.command == 'resume':
            engine.configure(args.id, options)
            store.set_paused(args.id, False)
            try:
                with store.lock('task:' + args.id):
                    task = store.get(args.id)
                    if task['status'] == 'needs_input' and task['data'].get('reason_code') in ('provider_wait', 'connection_wait', 'process_error'):
                        task['data'].pop('retry_at', None)
                        task['data'].update(retry_count=0, reason='', reason_code='')
                        store.save(task, 'received', 'retry_requested')
            except RuntimeError as error:
                if 'owns this task' not in str(error):
                    raise
            result = show(run_owned(args.id))
        elif args.command == 'feedback' and store.get(args.id)['data'].get('mode') == 'attached':
            from .attach import cli_feedback
            if args.done:
                engine.configure(args.id, {'done': args.done})
            task = cli_feedback(store, args.id, args.text)
            result = show(task)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        elif args.command == 'feedback':
            engine.configure(args.id, options)
            task = engine.feedback(args.id, args.text, args.provider)
            if not args.queue:
                task = run_owned(args.id)
            result = show(task)
            result['queued_feedback'] = store.inbox(args.id)
        elif args.command == 'verify':
            from .verifier import request_verification
            with store.lock('task:' + args.id):
                task = store.get(args.id)
                if task['data'].get('mode') == 'attached':
                    if not (task['data'].get('executor_result') or {}).get('finished'):
                        raise ValueError('Nothing claimed yet; run claim first')
                    task['data'].update(verification_pending=True, reason='', reason_code='')
                    task['data'].pop('checks_done_for', None)
                    task['data']['development']['phase'] = 'checking'
                    store.save(task, 'checking', 'verification_requested', {'turn': task['data'].get('turns', 0)})
                else:
                    from .simple_loop import migrate
                    if migrate(store, task):
                        request_verification(store, task)
            result = show(run_owned(args.id))
        elif args.command in ('on', 'off'):
            from .attach import set_switch, settings_view
            result = dict(set_switch(store, args.command, args.path, args.global_default), settings=settings_view(store, args.path))
        elif args.command == 'settings':
            from .attach import settings_view
            result = settings_view(store, args.path)
        elif args.command == 'hooks':
            from .attach import install_hooks, uninstall_hooks, hook_status
            hosts = args.host or [name for name in ('claude', 'codex') if shutil.which(name)] or ['claude']
            if args.action == 'install':
                result = {'installed': [install_hooks(host, args.home) for host in hosts],
                          'note': 'Hooks are inert until a project (or the default) is on: cosmos-orbit on [--global]'}
            elif args.action == 'uninstall':
                result = {'uninstalled': [uninstall_hooks(host) for host in hosts]}
            else:
                result = {host: hook_status(host) for host in hosts}
        elif args.command == 'service':
            from . import service
            if args.action == 'install':
                result = service.install(store.home, args.port, args.lang,
                                         home_explicit=bool(args.home or os.environ.get('HARNESS_HOME')),
                                         if_installed=args.if_installed)
            elif args.action == 'uninstall':
                result = service.uninstall()
            else:
                result = service.status()
        elif args.command == 'attach':
            from .attach import create, brief_text
            from .simple_loop import completion_items
            completion_items(args.done or [], [], 'user')
            prompt = sys.stdin.read(24001) if args.prompt == '-' else args.prompt
            host = args.host or store.preference('provider')
            if host is None:
                installed = [name for name in ('codex', 'claude') if shutil.which(name)]
                if len(installed) != 1:
                    raise ValueError('Choose --host codex|claude')
                host = installed[0]
            task = create(store, args.workspace, prompt, host, None, args.check, args.done, args.max_turns)
            print(brief_text(store, task, 'attach'), file=sys.stderr)
            result = show(task)
        elif args.command == 'done':
            from .attach import set_done
            task = set_done(store, args.id, args.text, 'user' if args.user else 'executor', args.add, args.keep, args.checks,
                            args.drop, [tuple(r) for r in args.replace], args.goal, args.because, args.rewrite)
            result = show(task)
            from .attach import follow_ledger
            follow_ledger(store, args.id)
            result['done_rev'] = task['data'].get('done_rev')
            result['revision'] = (task['data'].get('done_history') or [None])[-1]
            from .requirements import guide_notice
            notice = guide_notice(result['revision'], args.id)
            if notice:                             # advice only: the revision above is saved either way
                print(notice, file=sys.stderr)
                result['warning'] = notice         # on stdout too, where the executor reads
        elif args.command == 'evidence':
            from .attach import record_evidence, evidence_hints
            entry = record_evidence(store, args.id, args.item, args.note, args.argv_json, args.file, cwd=args.cwd)
            from .attach import follow_ledger
            follow_ledger(store, args.id)
            result = {'id': args.id, 'item': args.item, 'recorded': entry}
            hints = evidence_hints(entry)
            if hints:
                result['warning'] = hints
        elif args.command == 'asks':
            from .attach import asks_list
            import datetime as _dt
            rows = asks_list(store)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                nowt = _dt.datetime.now(_dt.timezone.utc)
                for row in rows:
                    try:
                        mins = int((nowt - _dt.datetime.fromisoformat(row['at'])).total_seconds() // 60)
                    except ValueError:
                        mins = 0
                    age = '%d분' % mins if mins < 120 else '%d시간' % (mins // 60)
                    print('• %s 전 · %s (%s%s) · %s · %s%s' % (
                        age, row['where'], row['task'], (' · 세션 ' + row['session'][:8]) if row.get('session') else '', ('막는 항목 ' + ' '.join(row['holds'])) + (' · 나머지는 진행 중' if row['goes_on'] else ' · 작업 대기'),
                        row['question'], ' (같은 질문 %d번 더)' % row['repeats'] if row['repeats'] else ''))
                if not rows:
                    print('답을 기다리는 질문이 없습니다.')
            return 0
        elif args.command == 'claim':
            from .attach import claim, run_verification
            from .recovery import ensure_worker
            settle = {'add': args.add, 'keep': args.keep} if (args.keep is not None or args.add) else None
            from .followup import parse_concept
            concepts = [parse_concept(raw) for raw in args.concept]
            task = claim(store, args.id, args.summary, args.remaining, args.question, settle=settle, concepts=concepts,
                         blocks=args.blocks, require_blocks=True)
            from .attach import follow_ledger
            follow_ledger(store, args.id)
            from .attach import open_asks, same_question
            asked = next((a for a in reversed(open_asks(task['data'])) if same_question(a['text'], args.question)), None) \
                if args.question.strip() else None
            if asked and asked.get('repeated_at') and asked['repeated_at'] >= (task['data'].get('claimed_at') or ''):
                print('Already asked at %s and not answered yet; the user was told then. Do not ask again: %s'
                      % (asked['at'][11:16] + ' UTC', (task['data'].get('objective_progress') or {}).get('next_action', '')[:300]
                         if task['status'] == 'working' else 'the task waits for the answer.'), file=sys.stderr)
            elif asked and task['status'] == 'working':
                from . import attention
                try:
                    shown = attention.deliver(store, task, 'Orbit: %s asks you (the work goes on meanwhile): %s'
                                              % (task['id'], asked['text'][:200]))
                    from . import voice
                    if voice.announce(store, '질문이 하나 있어요. 일은 계속하고 있어요.'):
                        shown.append('voice')
                except Exception as error:  # noqa: BLE001 - the question is recorded; patrol tells it again
                    shown = ['failed: %r' % (error,)]
                print('Question recorded (holds %s); the user is told (%s). Continue now: %s'
                      % (' '.join(asked['blocks']), ', '.join(shown) or 'next patrol round',
                         task['data']['objective_progress']['next_action'][:300]), file=sys.stderr)
            from .attach import blind_items, REVIEW_HINT
            from .requirements import guide_notice
            # the claim's own --add revision is the latest row; advice only, the claim went through
            guide = guide_notice((task['data'].get('done_history') or [None])[-1], args.id) if args.add else None
            if guide:
                print(guide, file=sys.stderr)
            blind = blind_items(task)
            blind_warning = None
            if blind:
                blind_warning = ('Only a note backs %s: %s: cosmos-orbit evidence %s %s --command \'["…"]\' [--cwd DIR]'
                                 % (', '.join(blind), REVIEW_HINT, args.id, blind[0]))
                print(blind_warning, file=sys.stderr)
            if task['data'].get('verification_pending'):
                task = run_verification(engine, args.id, checks_only=not args.wait)
                if task['data'].get('verification_pending') and not args.wait:
                    ensure_worker(store, idle_exit=90)
                    print('Fixed checks passed; the independent review runs in the background worker.', file=sys.stderr)
            result = show(task)
            if blind_warning or guide:           # on stdout too: a stderr-only line was filtered away (2026-11-08)
                result['warning'] = '\n'.join(w for w in (blind_warning, guide) if w)
        elif args.command == 'followup':
            from . import followup
            from .attach import current_task, project_root
            task = store.get(args.task) if args.task else current_task(store, project_root()[0])
            if args.mode:
                if args.here and task is None:
                    raise ValueError('No attached task in this checkout; give --task')
                result = followup.set_mode(store, args.mode, task if args.here else None)
            elif task is None:
                raise ValueError('No attached task in this checkout; give --task')
            elif args.known:
                print(followup.hide(store, task, args.known))
                return 0
            elif args.restore is not None:
                print(followup.restore(store, task, args.restore))
                return 0
            else:
                print(followup.card(task, args.n) if args.n else followup.listing(store, task))
                return 0
        elif args.command == 'brief':
            from .attach import brief_text, current_task, project_root
            task = store.get(args.id) if args.id else current_task(store, project_root()[0])
            if task is None:
                raise ValueError('No attached task in this checkout')
            print(brief_text(store, task, 'brief'))
            return 0
        elif args.command == 'detach':
            from .attach import detach
            result = detach(store, args.workspace, args.id)
        elif args.command == 'handoff-claim':
            from . import continuity, typist
            if args.taken_over:
                fresh = continuity.taken_over(store, args.taken_over)
                print(json.dumps({'taken_over': bool(fresh), 'session': fresh}))
                return 0 if fresh else 1
            if args.failed:
                failed_task = continuity.mod_failed(store, args.session, args.failed)
                print(json.dumps({'recorded': bool(failed_task), 'task': failed_task}))
                return 0 if failed_task else 1
            if args.release:
                held = continuity.release_held(store, args.session, args.release)
                print(json.dumps(dict({'released': bool(held)}, **(held or {}))))
                return 0 if held else 1
            if args.inflight is not None:
                carried = continuity.mod_inflight(store, args.session, args.inflight)
                print(json.dumps({'carried': carried}))
                return 0 if carried else 1
            if args.speaking:
                by = continuity.dictating(store, typist.detect())
                print(json.dumps({'speaking': bool(by), 'by': by}))
                return 0
            if args.still:
                from .supervision import hand_off_with_draft
                task_id, why = hand_off_with_draft(store, args.session)
                print(json.dumps({'claimed': True, 'task': task_id, 'carry_line': typist.CARRY_LINE} if task_id
                                 else {'claimed': False, 'reason': why}))
                return 0 if task_id else 1
            if args.typing:
                result = {'typing': True, 'waits': continuity.mod_typing(store, args.session)}
            elif args.hello:
                continuity.mod_hello(store, args.session)
                result = {'hello': True, 'handoff_prefix': continuity.HANDOFF_PREFIX,
                          'inflight_prefix': continuity.INFLIGHT_PREFIX,
                          'drafts': continuity.drafts_folder(store),
                          'background': continuity.background_on(store)}
            else:
                task_id, why = continuity.claim_handoff(store, args.session, 'mod')
                if not task_id:
                    print(json.dumps({'claimed': False, 'reason': why}))
                    return 1
                result = {'claimed': True, 'task': task_id, 'carry_line': typist.CARRY_LINE}
        elif args.command == 'move-session':
            from .attach import move_session
            result = move_session(store, args.session, args.since, args.also, args.apply)
        elif args.command == 'lessons':
            from .attach import lessons
            result = lessons(store, args.min)
        elif args.command == 'evolve':
            from . import evolve
            from .attach import LEARNED_KEY
            if args.reset_learned:
                store.preference(LEARNED_KEY, '{}')
            if args.mode or args.repo:
                evolve.configure(store, args.mode, args.repo)
            result = evolve.run(store, args.candidate) if args.run else evolve.view(store)
        elif args.command == 'supervision':
            from . import supervision
            result = supervision.configure(store, args.value)
        elif args.command == 'machine':
            from . import machine
            if args.ids and args.value != 'free':
                raise ValueError('machine %s takes no IDs' % args.value)
            if args.value == 'free':
                from . import holders
                result = holders.free(store, args.ids)
            else:
                if args.value:
                    machine.configure(store.home, args.value)
                result = machine.view(store)
        elif args.command == 'patrol':
            from . import patrol
            if not args.once:
                patrol.run_forever(store.home)
                return 0
            result = [{'task': task_id, 'session': session, 'outcome': outcome}
                      for task_id, session, outcome in patrol.sweep(store)]
        elif args.command == 'wake':
            from . import wake
            if not args.session and not args.surface:
                raise ValueError('wake needs --session or --surface')
            if args.check:
                rows = []
                for kind, value in [('session', s) for s in args.session] + [('surface', s) for s in args.surface]:
                    terminal, reason = wake.resolve(store, **{kind: value})
                    if terminal:
                        code, screen = wake._run(wake.screen_command(terminal))
                        reason = wake.read_state(screen) if code == 0 else 'unreadable'
                    rows.append({kind: value, 'state': reason})
                result = {'check': rows}
            else:
                result = wake.wake(store, args.session, args.surface, args.sender, args.when_busy)
        elif args.command == 'checkpoint':
            from .continuity import record_checkpoint
            result = {'id': args.id, 'checkpoint': record_checkpoint(store, args.id, args.next_step, args.notes, args.files,
                                                                     now_text=args.now_text, keep=args.keep, shifts=args.shifts,
                                                                     retire=args.retire),
                      'handoff_file': str(store.home / 'runs' / args.id / 'handoff.md')}
        elif args.command == 'offload':
            from . import offload
            explicit = args.session or None
            session, host, how = offload.here_session(store, explicit)
            if args.action == 'run':
                if args.global_default or args.model or args.at:
                    raise ValueError('offload run takes --cwd, --timeout, --label and the command; settings are separate')
                code, summary = offload.run(store, passthrough, args.shell_command, args.cwd, args.timeout, args.label,
                                            session)
                print(summary)
                return code
            if passthrough or args.shell_command or args.cwd or args.timeout or args.label:
                raise ValueError('a command is given to `cosmos-orbit offload run`')
            if args.global_default and args.session is not None:
                raise ValueError('Choose --session or --global, not both')
            mode = args.action if args.action in ('on', 'off', 'advise', 'block') else None
            changed = None
            if mode or args.model is not None or args.at is not None or args.action == 'reset':
                if args.session == '' and not session:
                    raise ValueError('No session found here (no CLAUDE_CODE_SESSION_ID, CODEX_THREAD_ID or known pane); '
                                     'give --session ID, or --global')
                if args.global_default:
                    scope = 'global'
                elif session:
                    scope = 'session'
                else:
                    raise ValueError('No session found here; add --global (or --session ID)')
                changed = offload.configure(store, scope, session, args.host or host or 'claude', mode, args.at,
                                            args.model, reset=args.action == 'reset')
            result = offload.view(store, session, args.host or host, how, changed=changed)
        elif args.command == 'lean':
            from . import lean
            from .offload import here_session
            session, host, how = here_session(store, args.session or None)
            if args.action == 'run':
                code, text = lean.run(store, passthrough, args.shell_command, args.cwd, args.timeout, args.label, session)
                print(text)
                return code
            if args.action == 'put':
                if args.file:
                    text = Path(args.file).expanduser().read_text(encoding='utf-8', errors='replace')
                else:
                    text = sys.stdin.read() if not sys.stdin.isatty() else ''
                print(lean.put(store, text, args.label, session, ' '.join(args.words + ([args.intent] if args.intent else [])),
                               args.cwd))
                return 0
            if passthrough or args.shell_command:
                raise ValueError('a command is given to `cosmos-orbit lean run`')
            if args.action == 'stats':
                result = lean.stats(store.home, args.days)
            else:
                mode = args.action if args.action in ('on', 'off', 'measure') else None
                changed = None
                if mode or args.at is not None or args.digest is not None or args.action == 'reset':
                    if args.global_default and args.session is not None:
                        raise ValueError('Choose --session or --global, not both')
                    if args.global_default:
                        scope = 'global'
                    elif session:
                        scope = 'session'
                    else:
                        raise ValueError('No session found here (no CLAUDE_CODE_SESSION_ID, CODEX_THREAD_ID or known '
                                         'pane); add --global, or --session ID')
                    changed = lean.configure(store, scope, session, mode, args.at, args.digest,
                                             reset=args.action == 'reset')
                result = lean.view(store, session, how, changed=changed)
        elif args.command == 'context':
            from .attach import project_root, current_task
            from . import continuity
            if args.value == 'background' and args.path in ('on', 'off', None):
                on = continuity.set_background(store, args.path == 'on') if args.path else continuity.background_on(store)
                print(json.dumps({'background': on, 'changed': args.path is not None,
                                  'note': 'the background handoff needs the Claude Code mod loaded (README: Background handoff)'},
                                 ensure_ascii=False, indent=2))
                return 0
            if args.value == 'idle-close':
                # `context idle-close [3d|on|off|reset]`: close sessions nobody used for days (idle_close)
                from . import idle_close
                print(json.dumps(idle_close.configure(store, args.path), ensure_ascii=False, indent=2))
                return 0
            from .offload import here_session
            session, _, how = here_session(store, args.session or None)
            if args.value == 'subagents':
                # `context subagents [5|off|reset] [--session [ID]]`: the limit, and this session's subagents
                from . import subagents
                print(json.dumps(subagents.view(store, args.path, session, how), ensure_ascii=False, indent=2))
                return 0
            if args.value == 'teammates':
                # `context teammates [300k|off|reset] [--session [ID]]`: the point for subagents, and this session's
                from . import teammates
                print(json.dumps(teammates.view(store, args.path, session, how), ensure_ascii=False, indent=2))
                return 0
            limit_change = None
            if args.value in continuity.LIMIT_KEYS:
                # `context midturn|ceiling|title [VALUE] [--session [ID] | --global]`: the scopes of offload's settings
                if args.global_default and args.session is not None:
                    raise ValueError('Choose --session or --global, not both')
                if args.path is not None:
                    if args.global_default:
                        scope = 'global'
                    elif session:
                        scope = 'session'
                    else:
                        raise ValueError('No session found here (no CLAUDE_CODE_SESSION_ID, CODEX_THREAD_ID or known '
                                         'pane); give --session ID, or --global')
                    limit_change = continuity.set_limit(store, args.value, args.path, scope, session)
                args.value, args.path = None, None
            elif args.session is not None and args.value is not None:
                raise ValueError('--session goes with context midturn, ceiling or title (or alone, to show that session)')
            if args.value is not None and args.path is None and ('/' in args.value or Path(args.value).expanduser().is_dir()):
                args.path, args.value = args.value, None  # `cosmos-orbit context PATH` shows that project
            root = project_root(args.path)[0]
            if args.value in ('auto', 'tell'):
                changed = {'handoff_mode': continuity.set_handoff_mode(store, args.value)}
            elif args.value == 'reset':
                changed = continuity.clear_threshold(store, root, args.global_default, args.host)
            elif args.value is not None:
                changed = continuity.set_threshold(store, args.value, root, args.global_default, args.host)
            else:
                changed = limit_change
            task = current_task(store, root)
            result = dict(continuity.threshold_view(store, root, args.host or (task['data'].get('host') if task else None),
                                                    session, how),
                          root=str(root), changed=changed,
                          task=task['id'] if task else None,
                          measured=continuity.context_view(task['data']) if task else None,
                          checkpoints=len(task['data'].get('checkpoints') or []) if task else 0)
            from .teammates import point as teammate_point
            at, source = teammate_point(store.home, 'claude')
            result['teammates'] = {'at': at, 'source': source, 'show': 'cosmos-orbit context teammates'}
            if result['measured'] and result['measured'].get('limit'):
                live_session = result['measured'].get('session')
                result['measured']['ceiling'] = continuity.ceiling_tokens(
                    result['measured']['limit'], continuity.limits_effective(store, live_session)['ceiling'])
        elif args.command == 'status':
            task = store.get(args.id)
            result = show(task)
            from .observer import snapshot
            projected = snapshot(store, args.id)['tasks'][0]
            result.update(operation=projected['operation'], observed_status=projected['status'],
                          process_health=projected['process_health'], runtime=projected['runtime'],
                          queued_feedback=store.inbox(args.id))
            if task['data'].get('development'):
                from .development import evidence_current
                result['evidence_current'] = evidence_current(task)
        elif args.command == 'events':
            result = store.events(args.id)
        elif args.command == 'messages':
            result = store.messages(args.id)
        elif args.command == 'list':
            if args.closed:
                from .lifecycle import closed_tasks
                result = closed_tasks(store, args.workspace)
            else:
                result = store.list()
        elif args.command == 'sessions' and (args.idle or args.keep or args.unkeep):
            from . import idle_close
            if args.keep or args.unkeep:
                result = idle_close.keep(store, args.keep or args.unkeep, on=bool(args.keep))
            else:
                decisions = idle_close.sweep(store, apply=False)
                if not args.json:
                    print(idle_close.preview_text(store, decisions))
                    return 0
                result = {'settings': idle_close.settings(store), 'sessions': decisions}
        elif args.command == 'sessions':
            from . import restore
            here = os.environ.get('CLAUDE_CODE_SESSION_ID') or os.environ.get('CODEX_THREAD_ID') or None
            found = restore.sessions(store, days=max(0, args.days), current=here, followed=args.followed)
            if not args.json:
                print(restore.text(found))
                return 0
            result = found
        elif args.command == 'go':
            from . import go, voice
            name = ' '.join(args.name).strip()
            if not name:
                rows = go.listing(store=store)
                if rows is None:
                    raise ValueError('Not in cmux: there is nothing to move between')
                result = {'workspaces': rows}
            else:
                want = go.asked(name + '로 가') or {'target': name, 'explicit': True}
                result = go.go(store, want['target'], korean=bool(go.HANGUL.search(name)), explicit=True)
                if result is None:
                    raise ValueError("Nothing in cmux is named '%s' (cosmos-orbit go lists what is)" % name)
                if result.get('speak'):
                    voice.announce(store, result['speak'])
                if not result.get('moved') and not result.get('here') and not result.get('asked'):
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    return 1
        elif args.command == 'listen':
            from . import listen
            if args.stop:
                result = {'asked_to_end': listen.stop_all(store.home)}
            else:
                how = args.how or listen.how_now(store)
                how = 'listen' if how == 'auto' else how
                stopped = None if args.from_hotkey or how == 'listen' else listen.from_terminal_stop()
                if stopped is not None:
                    print('듣고 있어요. 끝내려면 Enter (listening; press Enter to end)', file=sys.stderr, flush=True)
                    terminal, file_stop = stopped, listen.stop_file(store.home)

                    def stopped():                      # Enter here, or listen --stop / the shortcut elsewhere
                        if file_stop.exists():
                            try:
                                file_stop.unlink()
                            except OSError:
                                pass
                            return True
                        return terminal()
                result = listen.turn(store, how, korean=not args.english, stopped=stopped)
        elif args.command == 'voice':
            from . import voice
            from .offload import here_session
            session, _, how = here_session(store, args.session or None)
            if args.action in ('engines', 'install', 'use', 'remove'):
                from . import voice_engines
                if args.action == 'engines':
                    result = voice_engines.listing(store)
                elif not args.text:
                    raise ValueError('cosmos-orbit voice %s NAME (cosmos-orbit voice engines lists them)' % args.action)
                elif args.action == 'install':
                    result = voice_engines.install(store, args.text, args.allow_remote, out=sys.stderr)
                elif args.action == 'use':
                    result = voice_engines.select(store, args.text, args.allow_remote)
                else:
                    result = voice_engines.remove(store, args.text)
            elif args.action == 'claude':
                if args.text:
                    result = voice.set_claude_voice(args.text.strip().lower(), cwd=os.getcwd())
                    result['said'] = voice.said_for_claude(result)
                else:
                    heard, heard_from = voice.claude_voice(cwd=os.getcwd())
                    mode, mode_from = voice.claude_voice_mode(cwd=os.getcwd())
                    result = {'claude_voice': {True: 'on', False: 'off'}.get(heard, 'unset'), 'file': heard_from,
                              'mode': mode, 'mode_file': mode_from,
                              'set': 'cosmos-orbit voice claude hold|tap|on|off (or say "보이스 탭으로")'}
            elif args.action == 'listen':
                from . import listen
                if args.text:
                    how = listen.how_value(args.text)
                    if how not in listen.SHORTCUT_HOWS:
                        raise ValueError('cosmos-orbit voice listen auto|hold|listen|continuous|pinned|walkie')
                    result = voice.set_listen(store, how)
                    result['said'] = voice.SAID_ON_LISTEN[how]
                else:
                    result = {'listen': listen.how_now(store), 'set': 'cosmos-orbit voice listen auto|hold|listen|continuous|pinned|walkie (or say '
                                                                      '"올빗 듣기 홀드로")'}
            elif args.action == 'hotkey':
                from . import hotkey
                what = (args.text or 'status').strip().lower()
                if what == 'on':
                    result = hotkey.install(store, args.key)
                elif what == 'off':
                    result = hotkey.uninstall(store)
                elif what == 'status':
                    result = hotkey.status(store)
                elif what == 'run':
                    from .service import _program
                    program, extra = _program()
                    return hotkey.run(store.home, args.key or hotkey._settings_key(store), program, extra)
                else:
                    raise ValueError('cosmos-orbit voice hotkey on [--key K] | off | status')
            elif args.action == 'stop':
                result = {'stopped': voice.stop(store.home, session if args.session is not None else None)}
            elif args.action == 'voices':
                print(voice.voice_text(voice.voice_list(store)))
                return 0
            elif args.action == 'try':
                result = voice.try_voices(store, args.text)
            elif args.action == 'say':
                if not args.text:
                    raise ValueError('cosmos-orbit voice say "TEXT"')
                result = voice.say_now(store, args.text, args.voice_name)
            else:
                changed = None
                if args.action in ('on', 'off', 'auto', 'reset') or args.voice_name is not None or args.sentences is not None:
                    changed = voice.configure(store, 'global' if args.global_default else 'session', session,
                                              mode=args.action if args.action in ('on', 'off', 'auto') else None,
                                              voice=args.voice_name, sentences=args.sentences,
                                              reset=args.action == 'reset')
                result = voice.view(store, session, how, changed)
        elif args.command == 'here':
            from . import restore
            from .typist import detect
            pane = args.pane or (detect() or {}).get('target')
            here = os.environ.get('CLAUDE_CODE_SESSION_ID') or os.environ.get('CODEX_THREAD_ID') or None
            row = restore.cut_here(store, pane, host=args.host, session=here) if pane else None
            if args.shell:
                if row:
                    print(restore.shell_lines(row, restore.korean_locale()))
            elif args.json:
                print(json.dumps({'pane': pane, 'session': row}, ensure_ascii=False, indent=2))
            else:
                print(restore.here_text(row, pane))
            return 0 if row else 1
        elif args.command == 'shell-init':
            from . import restore
            if args.install or args.uninstall:
                result = (restore.install_shell if args.install else restore.uninstall_shell)(store, args.shell)
            else:
                print(restore.SHELL_SCRIPT, end='')
                return 0
        elif args.command == 'continue':
            from .attach import _pane
            from .lifecycle import reopen
            session = args.session or os.environ.get('CLAUDE_CODE_SESSION_ID') or os.environ.get('CODEX_THREAD_ID') or None
            result = reopen(store, args.id, session, pane=(_pane() or {}).get('target'))
        elif args.command == 'pause':
            store.set_paused(args.id, True)
            result = {'id': args.id, 'pause_requested': True}
        elif args.command == 'route':
            from . import routes
            if args.action == 'list':
                if args.json:
                    result = {'routes': routes.describe(store)}
                else:
                    print(routes.list_text(store))
                    return 0
            elif args.action in ('on', 'off'):
                result = routes.set_enabled(store, args.action == 'on', args.name)
            elif args.action == 'mode':
                if args.name not in (None, 'on', 'off'):
                    raise SystemExit('route mode takes on or off')
                result = (routes.set_mode(store, args.name == 'on') if args.name else
                          {'mode': 'carried' if routes.mode_carried(store) else 'host default'})
            elif not args.name:
                raise SystemExit('route %s needs a NAME' % args.action)
            elif args.action == 'add':
                result = routes.add(store, args.name, args.base_url, args.model, args.key, args.label, args.until,
                                    api=args.api, auth=args.auth)
            elif args.action == 'remove':
                result = routes.remove(store, args.name)
            elif args.action == 'key':
                try:
                    if args.remove:
                        result = routes.delete_key(store, args.name)
                    else:
                        result = routes.set_key(store, args.name, _read_route_key(args.name, args.clipboard))
                except ValueError as error:
                    print('Orbit: ' + str(error), file=sys.stderr)
                    return 2
            else:
                if routes.needs_terminal(store, args.name, passthrough) and not (sys.stdin.isatty() and sys.stdout.isatty()):
                    # A session started where nobody watches could be neither seen nor steered (2026-11-18: one
                    # started from an agent's own shell ran in the background of the pane the user was looking at).
                    print('Orbit: `route run` starts an interactive session and this shell has no terminal: it would '
                          'run where nobody sees it. Run it in the pane you watch — a switch does that by itself: '
                          'type the route\'s number or name there. (A one-off answer needs none: add `-- -p PROMPT` '
                          'for Claude Code or `-- exec PROMPT` for Codex.)', file=sys.stderr)
                    return 2
                try:
                    routes.run(store, args.name, carry=args.carry, extra=passthrough, force=args.force,
                               came_from=args.came_from, model=args.model, capsule=args.capsule,
                               code_mode=args.code_mode)
                except ValueError as error:
                    print('Orbit: ' + str(error), file=sys.stderr)
                    return 2
                return 0
        elif args.command == 'account':
            from . import accounts
            try:
                if args.action == 'list':
                    if args.json:
                        data = accounts.load(store)
                        result = {'accounts': accounts.ordered(data), 'in_use': accounts.live_uuid(),
                                  'auto': data.get('auto', True), 'threshold': data.get('threshold'),
                                  'switches': data.get('switches') or []}
                    else:
                        print(accounts.list_text(store, refresh=args.refresh))
                        return 0
                elif args.action == 'status':
                    print(accounts.list_text(store, refresh=args.refresh, only=args.name))
                    return 0
                elif args.action == 'add':
                    if not (sys.stdin.isatty() and sys.stdout.isatty()):
                        print('Orbit: `account add` opens a browser sign-in and waits for it: run it in a terminal you '
                              'watch (type `! cosmos-orbit account add` in a Claude Code prompt).', file=sys.stderr)
                        return 2
                    entry = accounts.add_login(store, args.email)
                    print('Orbit: added %s%s.' % (entry.get('email') or entry['uuid'],
                                                 ' (Claude Code is signed in to it now)' if entry.get('in_use') else ''))
                    print(accounts.list_text(store))
                    return 0
                elif args.action == 'import':
                    rows = (accounts.add_teamclaude(store, args.teamclaude or None) if args.teamclaude is not None
                            else [accounts.add_current(store)])
                    print('Orbit: holds %s.' % (', '.join(e.get('email') or e['uuid'] for e in rows) or 'nothing new'))
                    print(accounts.list_text(store))
                    return 0
                elif args.action == 'auto':
                    if args.name not in (None, 'on', 'off'):
                        raise SystemExit('account auto takes on or off')
                    data = accounts.settings(store, auto=None if args.name is None else args.name == 'on')
                    result = {'auto': data.get('auto', True), 'threshold': data.get('threshold')}
                elif args.action == 'threshold':
                    try:
                        value = float(str(args.name).rstrip('%')) / 100 if args.name else None
                    except ValueError:
                        raise SystemExit('account threshold takes a percentage, e.g. 98')
                    data = accounts.settings(store, threshold=value)
                    result = {'auto': data.get('auto', True), 'threshold': data.get('threshold')}
                elif not args.name:
                    raise SystemExit('account %s needs an account (its number in `account list`, or its email)'
                                     % args.action)
                elif args.action == 'switch':
                    print(accounts.switch_text(accounts.manual_switch(store, args.name)))
                    return 0
                elif args.action in ('on', 'off'):
                    entry = accounts.change(store, args.name, disabled=args.action == 'off')
                    result = {'account': entry.get('email') or entry['uuid'], 'disabled': entry['disabled']}
                elif args.action == 'priority':
                    if not (args.value or '').lstrip('-').isdigit():
                        raise SystemExit('account priority NAME N (lower is chosen first; default 100)')
                    entry = accounts.change(store, args.name, priority=int(args.value))
                    result = {'account': entry.get('email') or entry['uuid'], 'priority': entry['priority']}
                elif args.action == 'remove':
                    entry = accounts.remove(store, args.name)
                    result = {'removed': entry.get('email') or entry['uuid'],
                              'note': 'Claude Code is still signed in to it; Orbit only stopped holding it'
                              if entry.get('in_use') else ''}
            except accounts.AccountError as error:
                print('Orbit: ' + str(error), file=sys.stderr)
                return 2
        elif args.command == 'switch':
            result = {'queued': store.route(args.id, args.provider, args.model)}
        elif args.command == 'handoff':
            task = store.get(args.id)
            if task['data'].get('mode') != 'attached':
                task = engine.handoff(args.id)
            result = show(task)
            if args.write:
                from .attach import write_handoff
                result['handoff_file'] = write_handoff(store, task, args.write)
            elif task['data'].get('mode') == 'attached':
                from .attach import handoff_markdown
                print(handoff_markdown(store, task))
                return 0
        elif args.command == 'recover':
            result = show(engine.recover(args.id))
        elif args.command == 'result':
            with store.lock('task:' + args.id):
                task = store.get(args.id)
                presentation = task['data'].setdefault('presentation', {})
                changed = False
                for key, value, limit in [('result_file', args.file, 1000), ('title', args.title, 240), ('summary', args.summary, 2000)]:
                    if value is not None:
                        if not value.strip() or len(value) > limit:
                            raise ValueError('Invalid result ' + key)
                        presentation[key], changed = value, True
                if changed:
                    from .results import capture
                    capture(task)
                    if presentation.get('report_error'):
                        raise ValueError(presentation['report_error'])
                    store.save(task, task['status'], 'result_published')
                print(presentation.get('title') or task['prompt'])
                print('Status: ' + task['status'])
                print(presentation.get('report') or presentation.get('summary') or task['data'].get('last_summary', ''))
                if task['data'].get('reason'):
                    print(task['data']['reason'])
            return 0
        elif args.command == 'memory':
            from .memory import flush
            with store.lock('task:' + args.id) as lease:
                task = store.get(args.id)
                if args.flush:
                    for item in task['data'].get('memory', {}).get('outbox', []):
                        if item['status'] != 'stored':
                            item['retry_at'], item['attempts'] = 0, 0
                    store.save(task, task['status'], 'memory_retry_requested')
                    flush(store, task, (lease,))
                result = task['data'].get('memory', {'mode': 'off'})
        elif args.command == 'config':
            if args.brain_command is not None:
                command = json.loads(args.brain_command)
                if not isinstance(command, list) or not command or any(not isinstance(item, str) or not item for item in command):
                    raise ValueError('Brain command must be a nonempty JSON argument array')
                store.preference('brain_command', json.dumps(command))
            result = {'provider': store.preference('provider', args.provider), 'brain_command': store.preference('brain_command')}
        elif args.command == 'dashboard':
            from .observer import serve
            serve(store.home, args.port, not args.no_open, args.lang)
            return 0
        elif args.command == 'watch':
            from .observer import watch
            watch(store, args.interval, args.once, args.task, args.lang)
            return 0
        else:
            from .recovery import due
            from .memory import flush
            if args.interval < 1:
                raise ValueError('Worker interval must be at least one second')
            if args.background:
                from .recovery import ensure_worker
                print(json.dumps({'worker_pid': ensure_worker(store), 'running': True}))
                return 0
            if args.idle_exit and store.locked('worker'):
                # A transient worker (a pending review, the recovery pass at login) exists to make sure one runs.
                print(json.dumps({'worker': 'already running'}))
                return 0
            if args.when_calm:
                from . import recovery
                recovery.wait_until_calm()
                if store.locked('worker'):          # a hook or the dashboard started one while it waited
                    print(json.dumps({'worker': 'already running'}))
                    return 0
            with store.lock('worker'):
                last_active = time.time()
                while True:
                    for item in store.list():
                        task = store.get(item['id'])
                        controls_pending = store.inbox(item['id']) or store.routing(item['id'])
                        if store.paused(item['id']) or not due(task) and not controls_pending:
                            continue
                        pending_memory = any(row['status'] != 'stored' and row['attempts'] < 5 and row['retry_at'] <= time.time()
                                             for row in task['data'].get('memory', {}).get('outbox', []))
                        if pending_memory:
                            try:
                                with store.lock('task:' + item['id']) as lease:
                                    flush(store, store.get(item['id']), (lease,))
                            except RuntimeError:
                                pass
                        active = task['status'] in ('received', 'ready', 'running', 'working', 'checking', 'verifying', 'evaluating', 'paused')
                        if task['data'].get('mode') == 'attached':
                            active = bool(task['data'].get('verification_pending')) and task['status'] not in ('verified', 'stalled', 'interrupted', 'needs_input', 'closed')
                            if not active:
                                continue
                        if active or task['data'].get('recoverable') or store.inbox(item['id']) or store.routing(item['id']):
                            last_active = time.time()
                            try:
                                updated = engine.run(item['id'])
                                if updated['revision'] != item['revision']:
                                    print(json.dumps(show(updated), ensure_ascii=False), flush=True)
                                if task['data'].get('mode') == 'attached' and not updated['data'].get('verification_pending'):
                                    from .supervision import deliver
                                    deliver(store, updated)  # the review ended: its outcome reaches the waiting session
                            except RuntimeError as error:
                                if 'owns this task' not in str(error):
                                    print(str(error), file=sys.stderr)
                    if args.once or (args.idle_exit and time.time() - last_active > args.idle_exit):
                        break
                    time.sleep(args.interval)
            return 0
        if (args.command in ('start', 'resume', 'feedback') and not getattr(args, 'queue', False)
                and isinstance(result, dict) and result.get('retry_at') and result.get('status') == 'received'):
            from .recovery import ensure_worker
            result['background_worker_pid'] = ensure_worker(store)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if isinstance(result, dict) and result.get('status') in ('needs_input', 'stalled', 'interrupted', 'stale', 'blocked') else 0
    except (ValueError, RuntimeError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('Paused; saved execution will continue when resumed.', file=sys.stderr)
        return 130
    finally:
        store.close()


if __name__ == '__main__':
    sys.exit(main())
