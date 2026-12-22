"""Shared, model-free command reference for terminal and browser.

Two entrances, one ledger: attach to your own Claude Code or Codex session (hooks), or run unattended in a private clone.
"""
from html import escape

GROUPS = [
    ('Your own session (hooks)', [
        ('cosmos-orbit hooks install', 'Add the hooks (SessionStart, UserPromptSubmit, Stop, PreCompact, PreToolUse on shell calls, and SessionEnd and StopFailure for Claude Code) once. Inert until something is switched on. Run it again after an update that adds a hook.'),
        ('cosmos-orbit on --global   ·   cosmos-orbit on   ·   export ORBIT=on',
         'Three scopes, each with off: every project (--global), this project (Git root), this terminal session (environment). Precedence: terminal → project → global → off. Stored switches persist.'),
        ('cosmos-orbit context [350k | on | off | reset] [--global]   ·   export ORBIT_HANDOFF_AT=250k',
         'Mid-task handoff point, same three scopes as on/off (built-in 350k). Stored in <home>/settings.json (section "handoff"): '
         'the command writes it, a hand edit applies at the next hook event, reset removes a stored point. Without a value: '
         'the point, where it came from, the settings file and the live context here.'),
        ('cosmos-orbit context midturn on|off|block|reset   ·   cosmos-orbit context ceiling 1.5x|450k|off|reset   [--session [ID] | --global]',
         'During a turn: at each shell call past the handoff point the session is told once (again every 50k, firmer at the '
         'ceiling) to finish the step, record a checkpoint and end the turn (midturn, built in on; block = past the ceiling '
         'only Orbit\'s own commands run). Past the ceiling (built in 1.5x the point: 300k -> 450k) no gate defers the '
         'handoff: a question or an unsure message is handed over too, with the end of the last answer. This session '
         '(default) or --global; ORBIT_HANDOFF_MIDTURN / ORBIT_HANDOFF_CEILING for one terminal; shown by cosmos-orbit context.'),
        ('cosmos-orbit context title keep|off|reset [--session [ID] | --global]',
         'After a handoff the fresh Claude Code session keeps the name of the session it follows (the title the user gave '
         'it, else the one Claude Code generated from the user\'s first prompt), so the terminal tab is not renamed after '
         'the line Orbit submits. Built in keep; ORBIT_HANDOFF_TITLE for one terminal.'),
        ('cosmos-orbit context teammates [300k | off | reset] [--session [ID]]',
         'Teammates (Claude Code subagents started with a name) are not handed off like the session: past the point (built '
         'in: the host\'s handoff point, 300k) the lead\'s brief names each one with its size, once, again every 100k, and '
         'the teammate is told at its own shell calls to finish the step, write a handoff note and ask to be replaced. '
         'Advice only. Without a value: the point and this session\'s teammates as measured (unknown when unreadable).'),
        ('cosmos-orbit context subagents [5 | off | reset] [--session [ID]]',
         'At most this many subagents at once in one Claude Code session (built in 5): the Agent call past it is refused '
         'with the reason, and each start, refusal and end is recorded on the session\'s task. A session is told when it '
         'starts that a subagent is a new conversation (about 26k tokens before any work, measured) and to keep the work '
         'in its own conversation unless it cannot. Without a value: the limit and this session\'s subagents.'),
        ('cosmos-orbit context auto   ·   cosmos-orbit context tell',
         'Who types into a session\'s terminal (cmux, tmux): auto = Orbit types /clear at a handoff and wakes an idle session for a message; tell (default) = Orbit only tells.'),
        ('cosmos-orbit patrol --once   ·   cosmos-orbit supervision auto|tell',
         "Orbit's round, every minute inside the dashboard: a question waiting for you is told at once (terminal, and the desktop when the terminal posts no banner), again after 30 min and 2 h, and an hour before the 12-hour close; a session idle 5 min with work left and no supervisor is sent back (auto), at most twice per idle stretch, then you are told. ORBIT_PATROL=off stops the round."),
        ('cosmos-orbit machine   ·   cosmos-orbit machine on|off',
         "This machine's room. Before a heavy command (a test suite, a type check, a build: npm run typecheck, tsc, "
         'vitest, next build, xcodebuild, docker build, …) the PreToolUse hook measures the memory the kernel can still '
         'give, its pressure and the free disk, and what that kind of command took here (learned from its running '
         'processes, every call and every round); when there is no room beside the ones running it is refused with the '
         'reason and waits. One alone always starts unless the kernel reports critical pressure (warn: a fifth of the memory kept back). Under pressure or with the disk '
         'under half the memory, no idle session is woken (machine_busy). Built in on; ORBIT_MACHINE=off as a command '
         'prefix runs one anyway. Without a value: what is measured now, the sizes learned, what runs, recent grants '
         'and refusals.'),
        ('cosmos-orbit machine free   ·   cosmos-orbit machine free ID [ID …]',
         'Give memory back. Without an ID: who holds the memory now (each coding session with everything it started, '
         'automated browsers, Docker, each application) and what can be stopped, with its size and why: an MCP server '
         'or automated browser whose starter is gone, dev servers, containers, Docker itself. With IDs from that list: '
         'stops those, nothing else; Orbit never stops anything by itself. Each round of the dashboard also records who holds '
         'the memory (shown by cosmos-orbit machine after a restart as before_restart) and tells you once when it runs out.'),
        ('cosmos-orbit wake --session ID [--surface PANE] [--from NAME] [--when-busy wait|skip] [--check]',
         'A sender calls this right after delivering a message: the receiving session is woken when its input line is empty. Your own typing is never erased.'),
        ('cosmos-orbit account   ·   cosmos-orbit account add [--email ADDRESS]   ·   account import [--teamclaude [PATH]]   ·   account switch N   ·   account status [N] [--refresh]',
         "Your several Claude accounts, switched by changing Claude Code's own sign-in: no proxy in front of it, so Code Mode and Orbit keep working and every open session uses the new account within 30 seconds. add = Claude Code's own browser sign-in in a private folder (the current sign-in is not touched); import = the current sign-in, or a teamclaude proxy's accounts. The list (and status N) shows each account as the proxy's status did: in use or not, plan and tier, the 5-hour, weekly and per-model weekly usage as bars with the time to each reset, the sign-in's token state, priority and on/off, and the last switch. Sign-ins live in your keychain, never in a file."),
        ('cosmos-orbit account auto on|off   ·   account threshold PCT   ·   account on|off|remove N   ·   account priority N P',
         'Switching by itself (on by default): when the account in use reaches the threshold (98%) of its 5-hour or weekly window, read every few minutes by the round, or stops at its limit, Orbit signs Claude Code in to the account with room whose weekly window resets soonest (lower priority first). Not on a per-minute rate limit.'),
        ('cosmos-orbit route list   ·   cosmos-orbit route add NAME --base-url URL --model MODEL[,MODEL…] [--api anthropic|openai] [--auth bearer|x-api-key] [--key env:VAR|keychain:SERVICE] [--until YYYY-MM-DD] [--label \'…\']',
         'Where a session can run when the one in use hits its usage limit: claude and codex on your accounts, plus routes you add to any service — Claude Code on an Anthropic-compatible endpoint (--api anthropic, the default: Ollama\'s cloud, a local Ollama, a gateway) or Codex on an OpenAI Responses-compatible one (--api openai). A route may serve several models, the first its default. The key is your own, read only when a route starts; past --until a route is not offered, nor once its service refuses for payment (until route on NAME).'),
        ('cosmos-orbit route key NAME [--clipboard | --remove]',
         'Put your own key for a route into your macOS keychain (typed without echo, piped, or from the clipboard), or delete it. Never printed; each user keeps their own.'),
        ('cosmos-orbit route on|off [NAME]',
         'The switches. Without NAME: the whole offer (off = a limited session is left alone). With NAME: one route, built-in or added, kept out of the offer and of route run.'),
        ('cosmos-orbit route run NAME [--model MODEL] [--carry] [--code-mode on|off] [-- ARGS]',
         'Start that route in this terminal, on its default model or the one you name. A session stopped at its limit offers the usable routes (and each other model of theirs) at your next prompt, numbered; so does a session where you ask for it ("kimi로 바꿔줘", "다른 모델로", "switch to codex"). Type a number or a name and Orbit quits it and runs this in the same pane, carrying the conversation\'s context (and your request) to the new session, Claude Code or Codex. Code Mode the same way: say "코드모드 꺼줘" / "켜줘" (or --code-mode off|on; off adds the browser).'),
        ('cosmos-orbit offload run [--cwd DIR] [--timeout SEC] [--label NAME] -- ARGV…   ·   cosmos-orbit offload run --shell \'PIPELINE\'',
         'Run a test suite outside the conversation, with no model: a summary of at most 40 lines comes back (verdict, '
         'exit code, totals for pytest, unittest, go, cargo, jest, vitest, TAP and these verify scripts, the failing '
         'lines), the full output goes to <home>/offload/ (newest 200 kept). The exit code is the command\'s (124 on timeout).'),
        ('cosmos-orbit offload   ·   cosmos-orbit offload on|off|advise|block|reset [--session [ID] | --global]   ·   '
         'offload --model NAME [--host claude|codex]   ·   offload --at 150k   ·   export ORBIT_OFFLOAD=off',
         'The PreToolUse hook on shell calls: once this conversation is past the point (built in 150k, measured from the '
         'transcript at the call), a test suite run directly is told (advise = on) or refused (block) with the offload '
         'form and the model for a subagent (built in: haiku for Claude Code). Off by default. This session by default, '
         'or --global; precedence: session → ORBIT_OFFLOAD → global → built in. Without a value: what applies here.'),
        ('cosmos-orbit settings', 'Hook installation, switches, handoff points, offload and what applies in this folder.'),
        ('claude --dangerously-skip-permissions   ·   codex',
         'Your normal command. The first substantial prompt becomes the goal; every prompt, correction, evidence and verdict lands in the ledger; the brief returns after compaction and at the next session.')]),
    ('Inside the session (the executor calls these)', [
        ("cosmos-orbit done TASK_ID 'D1 …' [--add] [--keep] [--check ARGV_JSON]",
         'Write a revision of the result goals and verification goals. Required after every requirement change before a claim; fixed checks are append-only.'),
        ("cosmos-orbit evidence TASK_ID D1 --note '…' [--command '[\"python3\",\"-m\",\"pytest\"]'] [--file path]",
         'Evidence per item: a command actually run (exit code and output tail), a file fingerprint, or a note.'),
        ("cosmos-orbit checkpoint TASK_ID --next '…' [--notes '…'] [--now '…'] [--keep '…'] [--shift '…'] [--retire K2] [--file path]",
         'At the handoff point: the next step, what the ledger cannot know, and the handoff summary rewritten from the previous one (now · keep · subject shifts; Orbit builds one from the ledger if you write none). Then /clear or /new (typed by the user, or by Orbit in auto mode); the fresh session starts from it.'),
        ("cosmos-orbit claim TASK_ID --summary '…' [--remaining '…'] [--wait]",
         'Completion claim: fixed checks run now; a failure returns to you; a pass queues one independent read-only review.'),
        ('cosmos-orbit feedback TASK_ID "Correction"', 'Keep the original goal and add this correction. Repeated --done explicitly replaces the checklist.'),
        ('cosmos-orbit brief [TASK_ID]', 'Print what the hooks inject: goal, corrections, checklist, evidence, last verdict, stop reason.'),
        ('cosmos-orbit handoff TASK_ID --write docs/HANDOFF.md', 'Render the ledger as a Markdown handoff. Nothing is written by hand.')]),
    ('Unattended (private clone)', [
        ('cosmos-orbit start --provider codex --workspace /path/to/repo "Your request"',
         'Fix the goal, execute with the native CLI in an isolated clone, run fixed checks and independently test the completion claim.'),
        ('cosmos-orbit worker --background', 'Continue authorised queued work, pending reviews and interrupted calls after the terminal closes.'),
        ('cosmos-orbit service install [--port 55050] [--lang ko]   ·   service status   ·   service uninstall',
         'Start again at login: the dashboard is kept running, and one recovery pass continues work authorised before the shutdown. macOS launchd, Linux systemd --user.'),
        ('cosmos-orbit resume TASK_ID   ·   cosmos-orbit pause TASK_ID', 'Continue after a pause, or stop at a safe boundary. A user pause is never cleared by recovery.')]),
    ('Inspect', [
        ('cosmos-orbit dashboard', 'The same goals, evidence, checks, reviews and stop reasons as the terminal, for both entrances.'),
        ('cosmos-orbit watch --once   ·   cosmos-orbit status TASK_ID', 'One model-free snapshot, or the full record of one task.'),
        ('cosmos-orbit sessions [--days 7] [--followed] [--json]',
         'After a restart: the sessions that never ended, newest first (cut off by the restart, closed without ending, '
         'open now), each with its folder, task, next step and the command that resumes it in the folder it started in '
         '(claude --resume ID · codex resume ID). The first session after a restart is told once. Or ask in words in any '
         'session ("세션 목록 보여줘", "show my sessions"): the list comes numbered, and a number reopens that session in '
         'a new cmux tab or tmux window (an open one: its tab comes forward).'),
        ('cosmos-orbit here [--host claude|codex] [--pane PANE] [--json]   ·   cosmos-orbit shell-init [zsh|bash] [--install | --uninstall]',
         'After a restart, in one terminal pane: the session the restart cut off there and the command that takes it up '
         '(exit 1 when there is none, or once another session has started in the pane since). shell-init --install '
         'makes a plain `claude` or `codex` typed in such a pane ask first whether to take that session up: yes resumes '
         'it in the folder it started in, no starts afresh. A new session started there is told about it first, at its '
         'start and its first prompt, in place of a closed task that only reads alike. ORBIT_TAKE_UP=off: no question.'),
        ('cosmos-orbit voice on|off|reset [--session [ID] | --global]   ·   voice [--voice NAME] [--sentences N]   ·   voice stop   ·   voice say TEXT',
         'Answers read aloud, on from the install (voice off --global turns it off). When a turn ends, the session in '
         'the pane the keyboard is in reads the start of its answer, without code, tables, links or paths (3 sentences '
         'built in); any other session says one line ("<workspace> 세션이 답을 마쳤어요"). One voice at a time; new input '
         'in a session stops what it was reading, voice stop stops all. Korean answers use a Korean voice (Yuna first). '
         'This session by default, ORBIT_VOICE=on|off for a terminal, or --global; without a value: what applies here.'),
        ('cosmos-orbit go [NAME]   ·   in a session: "루미 위젯으로 옮겨 줘", "3번으로 가", "옆 칸으로", "다음으로"',
         'Move the screen and the keyboard to another cmux session: a workspace by its sidebar name or number, a pane '
         'by its tab title, the other pane, the next or previous workspace. Said or typed as a short prompt it is not '
         'sent to the model; a name nothing matches goes on to the model, several alike are named back and nothing '
         'moves. The move is said aloud when answers are read aloud. Without a name: what can be named.'),
        ('cosmos-orbit verify TASK_ID', 'Recheck a claimed result now: fixed checks plus one independent review. Missing evidence is not completion.'),
        ('cosmos-orbit lessons', 'Corrections repeated across tasks: candidates for a guard rule, counted from the ledger.'),
        ('cosmos-orbit evolve   ·   cosmos-orbit evolve --reset-learned', 'What this installation learned locally from the executor\'s decisions (never in the code), or forget it.'),
        ('cosmos-orbit evolve --mode propose|merge --repo PATH', 'Maintainers: repeated Orbit defects fixed in a worktree behind four gates (checks, no personal traces, no vocabulary, general review).')])
]
NOTE = ('Use --home PATH (or HARNESS_HOME) consistently for hooks, worker and observers. '
        'Viewing help, briefs or the dashboard never starts model work; the only model call after a claim is the one review.')


def terminal_guide():
    lines = ['COSMOS ORBIT / COMMAND REFERENCE', NOTE]
    for title, entries in GROUPS:
        lines.append('\n' + title.upper())
        for command, description in entries:
            lines.extend(['  ' + command, '    ' + description])
    return '\n'.join(lines)


def browser_guide():
    blocks = ['<p class="fine">' + escape(NOTE) + '</p>']
    for title, entries in GROUPS:
        blocks.append('<h3>' + escape(title) + '</h3>')
        for command, description in entries:
            blocks.append('<div class="command-item"><code>' + escape(command) + '</code><p class="fine">' + escape(description) + '</p></div>')
    return ''.join(blocks)
