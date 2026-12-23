# Cosmos Orbit

**Keep your AI work in orbit.** Part of the Cosmos family: Cosmos AIOS,
[Cosmos Brain](https://github.com/honeyground-org/local-brain) and Cosmos Orbit.

[Source](https://github.com/honeyground-org/cosmos-orbit) · [Apache-2.0 licence](LICENSE) ·
[Interactive demo](https://honeyground-org.github.io/cosmos-orbit/) ·
[Cosmos Brain (local-brain)](https://github.com/honeyground-org/local-brain)

### [Launch the interactive engine room →](https://honeyground-org.github.io/cosmos-orbit/)

[![The Cosmos Orbit engine room: AI session cores, context and verification layers, live signals. Click to open the interactive demo.](docs/assets/engine-room.jpg)](https://honeyground-org.github.io/cosmos-orbit/)

**▶ https://honeyground-org.github.io/cosmos-orbit/**

**Rotate it. Zoom in. Inspect an engine. Watch signals travel through Orbit.**

Explore 12 synthetic sessions, animated context and verification layers, attached sessions with
their live context and checkpoints, and session details directly in your browser. No installation,
account or AI calls required. This is an interactive preview of the real UI, not a recording.
GitHub README pages cannot run JavaScript, so the preview opens on GitHub Pages. It starts in
English; the language menu offers six languages and remembers your choice.


A local companion for **Codex CLI or Claude Code**. A CLI session forgets its goal when the
context is compacted, grades its own work, and ends when its process ends. Orbit is the layer
that holds what the session cannot hold for itself: the original goal and every correction,
evidence per completion item, one independent review of the completion claim, and a replayable
ledger from which handoffs and measurements are generated. Two entrances, one ledger: attach Orbit
to the session you already use, or run a request unattended in a private clone. Either engine works
alone. Brain is optional. Orbit never commits, pushes or deploys task changes.

> **Pairs with [Cosmos Brain (local-brain)](https://github.com/honeyground-org/local-brain)**, an
> open-source memory system for coding agents that lives on your machine. Orbit keeps one task on
> course; Brain carries your decisions, lessons and project context into every session. Related
> memories attach as you type, the guidance you once wrote appears right before a risky push or
> migration, and eleven MCP tools answer when the agent asks. Local index, zero dependencies,
> Apache-2.0, works with Claude Code, Codex and any MCP client.
>
> ```sh
> git clone https://github.com/honeyground-org/local-brain ~/tools/local-brain
> cd ~/tools/local-brain && ./install.sh --with-hook --with-guard
> ```

## Why Orbit does so little

Claude Code and Codex do their best work with the fewest constraints. Orbit does not start your
session, does not wrap your terminal and does not sit between you and the model. Every extra rule, planning
call, per-turn manager or wrapper costs tokens and attention, and a harness that over-manages the
model produces worse results than the CLI on its own. That gap will widen, not narrow, because the
native CLIs keep improving.

Orbit is designed from that premise. It does not plan for the model, does not manage it turn by
turn, and calls no model while nothing is wrong. It takes over only the management points a session
cannot hold for itself:

1. the original request and every later correction, fixed and re-presented after compaction and
   at the next session;
2. evidence per completion item, recorded from commands actually run;
3. one independent, read-only review of the completion claim, in a fresh context;
4. a durable ledger that survives the process, from which handoffs and measurements are generated;
5. a lean context: a long session re-reads everything on every turn, so at a measured point the work
   continues in a fresh session rebuilt from the ledger instead of dragging the whole history along.

Everything else is left to the native CLI, and Orbit judges itself by one thing: the result.

### At a glance: what Orbit does for you

| | What happens | Why it matters |
|---|---|---|
| **The goal survives** | Your request and every correction are fixed in a ledger and re-presented after compaction and in the next session. | A compacted session no longer forgets what you asked for. |
| **An independent review** | A completion claim needs evidence per item and passes one read-only review in a fresh context. | The session does not grade its own work. |
| **Handoff at a measured point** | At 300k tokens in Claude Code, 250k in Codex (a setting) the work continues in a fresh session rebuilt from the ledger; **in cmux or tmux Orbit types `/clear` itself** and your next request runs there. | 31–51% fewer cost-equivalent tokens on 99 real sessions; nothing to retype ([details](#context-and-mid-task-handoff)). |
| **Finished work closes in order** | When the review verifies a round you pick end, continue or keep; a session with no prompt for 3 days is closed the same way (handoff, memory with Brain, `/exit`), as complete or as stopped with work left. | Idle terminals no longer hold memory for days, and the session list says which work was finished ([details](#after-days-without-a-prompt-the-session-closes)). |
| **Messages wake an idle session** | When another session (Codex or Claude Code) sends a message, **the receiving session is woken by itself** once its input line is empty. **Your own typing is never erased.** | No more typing "check it" into a session to make it read its mail ([details](#messages-between-sessions-an-idle-session-wakes-up-by-itself)). |
| **Self-evolution in two layers** | **What your use teaches stays on your machine as data; only general fixes can reach the code**, through four gates. | Orbit improves without the code becoming personal ([details](#self-evolution-agent-orbit-improves-itself-without-making-the-code-personal)). |
| **The machine's room** | Before a type check, a test suite or a build, the hook measures the memory, the kernel's pressure, the disk and what that kind of command took here; **with no room beside the ones running, it waits**. One alone always runs. Under pressure no idle session is woken. | Parallel sessions and subagents no longer fill the memory together until the system kills hundreds of processes ([details](#the-machines-room-heavy-commands-wait-their-turn)). |
| **One view of all of it** | The engine room and `cosmos-orbit watch` show tasks, evidence, reviews, the handoff mode, the panes a message can wake and the self-evolution mode. | What Orbit did is visible, not assumed ([details](#observe-the-same-work)). |

## Attach Orbit to the session you already use

Requires macOS or Linux, Python 3.9+, Git, and an installed, authenticated provider CLI.
Install once:

```sh
git clone https://github.com/honeyground-org/cosmos-orbit.git
cd cosmos-orbit
./install.sh
cosmos-orbit hooks install        # SessionStart · UserPromptSubmit · Stop · PreCompact · PreToolUse on shell calls (+ SessionEnd for Claude Code)
```

The hooks are inert until something is switched on. Then use your normal command: `claude`,
`claude --dangerously-skip-permissions` or `codex`. Nothing else changes.

### Switches: three scopes, each on or off in one command

| Scope | On | Off | Lasts |
|---|---|---|---|
| Every project, every `claude` and `codex` command | `cosmos-orbit on --global` | `cosmos-orbit off --global` | until changed; stored in the Orbit store |
| One project (its Git root; run inside it, or give `PATH`) | `cosmos-orbit on` | `cosmos-orbit off` | until changed; stored per project |
| Every repository under a folder (a workspace that is not itself a repository) | `cosmos-orbit on ~/work` | `cosmos-orbit off ~/work` | until changed; the nearest switch wins, so `off` in one repository still silences it |
| One terminal session | `export ORBIT=on` (or `ORBIT=on claude`) | `export ORBIT=off` or `unset ORBIT` | that shell only |

Precedence, highest first: terminal session → project → enclosing folder → global → off. So `on --global` plus
`off` in one project means "everywhere except here", `off --global` plus `on` in a few projects
means "only there", and `ORBIT=off` silences one terminal whatever the stored switches say.
`cosmos-orbit settings` prints the global default, every project switch, the environment, and
which one applies in the current folder. Outside a Git repository, or wherever the result is off,
the hooks return nothing and cost nothing. `cosmos-orbit hooks uninstall` removes the hooks; a
backup of each host file is kept beside it.

One Codex detail: its workspace-write sandbox blocks writes outside the checkout, so the
executor's `cosmos-orbit done/evidence/claim` calls need the Orbit store added to
`sandbox_workspace_write.writable_roots` (in `~/.codex/config.toml`, or
`codex -c 'sandbox_workspace_write.writable_roots=["~/.local/share/local-harness"]'`). The hooks
themselves run outside that sandbox and need nothing. Codex asks once to trust new hooks.


Several sessions can be open in one project at once. Each session works on its own task: a new
terminal or a `/clear` only takes over an existing task when a handoff checkpoint invited it (one
taker) or when the sessions that held it have ended (Claude Code reports SessionEnd; Codex does not,
so a Codex task stays with its session until a handoff). Only a session that is new when Orbit first
sees it can take over; a session already open without a task — or one that was mid-conversation when the
switch was turned on — starts its own. A conversation resumed under a new id keeps its own task. Prompts
from one session never land in another session's task, and a session keeps its open task wherever its
shell moves (`cd` into another repository does not switch tasks). Host notifications are ignored.

What happens in an attached session:

1. The first substantial request becomes the goal; a question starts nothing. A new task keeps the
   user's last few prompts from the host's transcript as context, so a short follow-up ("fix it")
   still means something to a fresh session and to the reviewer. Every later prompt is recorded; a
   prompt that answers an open question is applied as a correction. The goal is never silently rewritten.
   Corrections typed with `cosmos-orbit feedback` are marked as command-line corrections: the
   executor's own shell can run that command, so the reviewer weighs them as claims. Your prompts
   are your words.
2. At session start, after compaction, and whenever it changed, the hook hands the executor a
   short **brief**: goal, corrections, the completion checklist with evidence counts, the last
   verdict, the stop reason, the latest checkpoint and the exact commands to record evidence and
   claim. After a handoff it leads with the handoff summary (now · keep · subject shifts) instead of
   replaying old corrections. A brief that is already in the session's context is not repeated.
3. The executor, your own session, proposes the checklist and records evidence as it works:

   ```sh
   cosmos-orbit done TASK_ID 'add(2,3) returns 5' 'subtraction is no longer used'
   cosmos-orbit evidence TASK_ID D1 --note 'verify.py passes' --command '["python3","verify.py"]'
   cosmos-orbit claim TASK_ID --summary 'add fixed' [--remaining '…'] [--wait]
   ```

   Prefer a command Orbit runs over a note: the reviewer is sandboxed (no network, Docker, services
   or this ledger) and cannot check a note, so note-only items come back `unclear`. Orbit says so on
   stdout when a note is recorded and when a claim leans on one. `--cwd DIR` runs the command in
   another folder (a second repository); a command that exits non-zero is named as a failure; a file
   outside the workspace is read with `--command '["cat", "PATH"]'`.

4. `claim` runs the fixed checks immediately. A failure is returned to the executor, and the Stop
   hook keeps the turn open until it is fixed; nobody is asked to intervene. A pass queues one
   read-only review in a fresh context (`--wait` runs it now). Unmet items come back in the next
   brief; `verified` closes the task.
5. **Every stop is managed.** Orbit reads from the ledger why the session stopped (no model call),
   records it as the task's state (`MANAGER` line in the brief, `manager_decision` in the events) and
   gives the one next step that fits:

   | Why it stopped | What Orbit does |
   |---|---|
   | Items still have no evidence | Sends it back with those items by name (and the last checkpoint's next step) |
   | Every item has evidence, nothing claimed | Tells it to verify the result against the goal and claim |
   | The review returned unmet items | Sends back the unmet items and the reviewer's fix list |
   | A fixed check failed · the request changed | Fix the check · revise the goals, then continue |
   | Claimed, review running | Lets it stop; the supervisor waits and resumes it if the review comes back unmet |
   | A question for the user (`needs_input`) · paused · handoff | Lets it stop; nothing is resumed, no supervisor opens |
   | Verified | Complete: the review passed against the goal; the round is complete and the next Stop offers end, continue or keep |

   A progress report or `claim --remaining` is not a reason to stop. A question the user has already
   answered no longer counts as waiting, and the executor's `--remaining` list counts only until the
   user speaks again. A claim without evidence is returned unmet.
6. A lightweight observer covers sessions that become idle anyway and reviews that return unmet after
   the executor has stopped. It starts only when the manager has work to resume or a review to wait for,
   and the session it resumes receives the manager's instruction with it. In cmux/tmux, `cosmos-orbit supervision auto` submits one continuation only
   when the bound session has an empty input line. It never clears text or interrupts a busy host.
   `cosmos-orbit supervision tell` uses notification only. This setting is separate from `context auto|tell`;
   until explicitly set it inherits that existing preference. Unsupported terminals are recorded as
   unavailable; they are not claimed to have resumed. Pause, input dependency, session replacement and
   Orbit off cancel supervision. Pending context handoffs take precedence; the supervisor waits for them.
   After two synchronous Stop blocks in one turn, the rate-limited observer takes over. Wake limits and one delivery per stopped turn prevent duplicate sends.
   The observer is a background process and opens no terminal of its own, in cmux as in tmux. It leaves
   when nothing is left to resume, or when the same state has lasted 15 minutes (60 while a review runs);
   the next Stop starts one again if one is needed. Model calls Orbit makes itself (a review, an owned
   executor) run with `ORBIT=off`, so they never show up as user sessions or tasks.
7. **The round** (`cosmos-orbit patrol`) covers what no Stop can: a session that sits at its input line runs no hook.
   The dashboard (kept running by the login service) walks every open task once a minute:
   - **A question waiting for you is told** — at once, again after 30 minutes and 2 hours, and an hour before the
     12-hour close. Before this, a session's own question (`claim --question`) was shown nowhere (12 of 17 in two
     weeks) and 15 closed unanswered. The notice goes to the session's terminal (cmux posts a macOS banner with it)
     and to the desktop (macOS Notification Center, Linux `notify-send`) when the terminal posts none: tmux, an
     unknown terminal, a pane that is gone. A notice is not activity: the task still closes when it would have.
     `ORBIT_DESKTOP_NOTIFY=off` keeps notices in the terminal.
   - **An unfinished session nobody drives is sent back** — when the manager has work to resume (never a
     question, never a task without completion items), the session's last hook was 5 minutes ago or more, no
     supervisor holds it and its screen shows an empty input line, the round types the same continuation, under
     the same rules (`supervision auto`, the hourly wake bound). One idle stretch gets at most two; a session that
     still does not move, or one in a terminal Orbit cannot type into, is told to you once instead. Measured before:
     the supervisor left after 15 unchanged minutes 30 times in two weeks and nothing started it again, and about
     ten unfinished tasks sat until the 12-hour close.
   - **A session nobody used for days is closed** — at most every 10 minutes, in order, as complete or as stopped
     with work left ([After days without a prompt](#after-days-without-a-prompt-the-session-closes)).
   `cosmos-orbit patrol --once` runs one round by hand; `ORBIT_PATROL=off` keeps the dashboard from running it.
   When the pane a session's hooks named cannot be read (Codex can run hooks in its app-server daemon,
   which names the pane the first Codex of that home started in), the observer uses the one pane whose
   bottom rows name the task above an empty input line, and shows a decided outcome there; none or two,
   nothing is typed. Measured 2026-11-06 in a real cmux Codex pane whose hooks named a surface that did
   not exist: before, the session sat ten minutes with nothing typed; after, the continuation reached it
   one second after the observer started, and the automatic handoff in that pane went through as well.
7. `cosmos-orbit handoff TASK_ID --write docs/HANDOFF.md` renders the ledger as Markdown. No
   handoff is written by hand. `cosmos-orbit lessons` lists corrections repeated across tasks, the
   candidates for a guard rule.

`cosmos-orbit attach --workspace . --check '["python3","verify.py"]' --done '…' 'Your request'`
creates the same ledger explicitly, with fixed checks the model cannot change. `cosmos-orbit brief`
prints what the hooks inject. `cosmos-orbit detach` closes a task without verification.
`cosmos-orbit move-session <session> [--since <ISO time>] [--also <session>]` moves a session's requests off a
task it was bound to by mistake onto a new task of its own, with the corrections and checkpoints they made; the
old task keeps a record of what moved. It prints the plan; `--apply` does it.

### After the work: verified, reopened, closed, continued

- **Verified is done, and stays done.** The review that verifies a task fixes that *round* complete: its goal and the
  items it met stay recorded on the task. If the session that did the work makes another substantial request while the
  task is still open, that request opens the next round of the same task: `working` again, its goals marked to revise
  (`REOPENED` in the brief), and a review of its own. The brief then opens with the round being worked on
  (`ROUND 2 (since …; 1 earlier round complete)`) and names the first request after it, and the reviewer of a later
  round judges only that round, told which rounds were verified before. Measured 2026-11-24: one task had been verified
  three times over three requests and its brief still opened with the first, so a fresh context took the first request
  for the work to do. `handoff --write` lists the rounds. A request from another terminal starts a new task.
- **A complete round asks you what next.** The notice names the round and how many goals were verified, and offers
  three answers, each typed on a line of its own: `end` (`종료`), `continue` (`이어서`) or `keep` (`그대로 두기`). It
  is shown with the review's outcome and once more at the session's next Stop. `end` closes the session in order: a
  handoff checkpoint, memory when Brain is configured for the task, then `/exit` typed into the pane (cmux or tmux;
  elsewhere you are asked to type it); the task closes as complete. After `continue` or `keep` the session stays open
  and your next request opens the next round. The answer runs no turn, and the line Claude Code puts back into the
  input after the hook blocked it is emptied.
- **Untouched for 12 hours, a task closes** (status `closed`): a verified one (reason `verified`) and an
  unfinished one whose sessions went quiet (reason `idle`). "Untouched" counts both the task's own record and the
  last hook of every live session bound to it, so a terminal still in use keeps its task open; a task waiting for
  Orbit's own review never closes this way. Nothing is deleted, and the closed task's sessions are ended, so no new
  terminal picks it up as "nobody is on it". Every hook makes the check first, before the hook itself counts as activity.
- **A closed task comes back only when you ask.** `cosmos-orbit list --closed [--workspace .]` lists closed tasks
  with their goal, when and why they closed, and their last checkpoint. `cosmos-orbit continue TASK_ID` takes one
  back: run inside Claude Code or Codex, that session works on it from its next prompt (`--session` names another),
  and a task the session had just started for the same request closes and its requests move over; a task taken back
  after a verified round opens its next round. Run from a plain
  shell, the next new session in the task's folder takes it. The one exception: the session that worked on a task
  closed for inactivity comes back with a go-ahead ("이어서 진행해", "continue") — the same conversation going on, so
  the task reopens by itself (a night with the computer off closes every open task). Orbit never links a new request
  to a closed task by itself. When a new request looks like one (shared words with its goal or last checkpoints, closed within 7 days, or
  the same session), the brief names it in one line, as a suggestion.

### After days without a prompt: the session closes

A task closes after 12 hours untouched, but its session goes on running: measured 2026-11-24, of five live Claude Code
sessions two had had no input for 21–22 hours and held 558 MB and 237 MB of memory. So a session with no prompt from
you for **3 days** (built in, on by default) is closed by Orbit in the same order as your own `end`: a handoff
checkpoint, memory when Brain is configured for the task, then `/exit` typed into its pane. A task whose round was
verified closes as complete; one with work left closes as stopped, with its open items counted; a task another live
session still works on stays open, and only the idle session ends. Only sessions working on an Orbit task are
considered, and the time counts from your last prompt in that session.

Orbit's round (the dashboard service) runs it at most every 10 minutes and closes a session only where its pane shows
an empty input line. It leaves a session alone while a turn runs, while text you typed and did not send is in the
input, at a permission question or any screen it cannot read as an empty input, while a review runs, in a terminal
Orbit cannot type into, and when you kept it. One limit: Claude Code's prompt suggestion (the grey text in the input
after a turn) reads the same as typed text on a plain screen (cmux gives no colours; measured 2026-11-24 in a live
pane), so a session showing one is left as well; `promptSuggestionEnabled: false` in Claude Code's settings lets those
sessions close.

```sh
cosmos-orbit sessions --idle              # what would close now, and why the rest stays (nothing is closed)
cosmos-orbit sessions --keep SESSION      # never close this session for being idle (--unkeep SESSION undoes it)
cosmos-orbit context idle-close 3d        # or 12h · on · off · reset (settings.json "idle_close")
```

Closed tasks of the last 7 days appear in the session list asked for in words (below), as *stopped* (work left) or
*complete*; a number takes that task back by handoff in a new tab.

### After a restart: the sessions it cut off

A restart ends every open session at once. Orbit keeps the last hook of every session it serves,
so it always knows when each one last worked. `cosmos-orbit sessions [--days 7] [--followed] [--json]` lists the
sessions that never ended, newest first, grouped as *cut off by the restart* (last activity before this boot),
*closed without ending* (no host runs it now) and *open now* (a host still runs it: its session ID, or its pane
running a host while it is that pane's newest session). Each line has the folder, the task and its next step (or the
last request), and the command that takes it up again, ready to paste:

```
  2026-11-21 08:55  claude  /Users/me/projects
      task 3f2a9c1e7b40 (working): Ship the PDF app to the stores
      next: wait for review; then the landing page
      $ cd /Users/me/projects && claude --resume 2b7e4c1a-9d3f-4e8a-b6c2-5f1d0a7e3c94
```

The command runs in the folder the session started in, read from its own transcript (Claude Code finds a session to
resume by that folder; a session that cd'd elsewhere would not be found from there), and Codex sessions resume with
`codex resume ID`. Last activity is the newer of the last hook and the transcript, so a turn the restart cut mid-way
counts. A session a newer one followed in the same pane (a /clear, a handoff) is left out; `--followed` shows it.
The first session that starts after a restart is told once how many sessions it cut off and to run
`cosmos-orbit sessions`. A Claude Code session started in Code Mode resumes only with Code Mode on.

A power cut leaves no SessionEnd at all. A restart from the menu, a closed terminal or a quit app signals Claude Code
instead, and it reports SessionEnd with reason `other` (measured on Claude Code 2.1.330: SIGHUP and SIGTERM report
`other`, `/exit` reports `prompt_input_exit`). Orbit used to forget a session at any SessionEnd, so the session that
was working before the 2026-11-23 restart (signalled 42 s before the new boot) was missing from the list and from the
notice. A session a signal ended is now kept for this list only (nothing wakes it): ended before this boot it is cut
off, ended since it is closed. A session you ended with `/exit` is not listed, one resumed since is listed once, and
the kept records go after 30 days.

Or just ask in your own session, in words: "세션 목록 보여줘", "세션 이어서 하고 싶어", "show my sessions". The prompt
hook answers with the same list, numbered and in plain words (in the language you asked in), and no turn runs:

```
Orbit: 이어서 할 수 있는 세션 3개 (최근 7일 · 이번 부팅 2026-11-21 08:40)
번호를 입력하면 그 세션이 새 탭에서 이어서 열립니다. 여러 개는 "1 3", 끊긴·닫힌 세션 전부는 "전부".

[진행 중 · 재부팅으로 끊긴 세션]
  1  11-21 08:12 · ~/projects
     하던 일: Ship the PDF app to the stores
     다음 할 일: wait for review; then the landing page
  2  11-20 23:40 · ~/projects/site · Codex
     하던 일: port the parser

[진행 중 · 지금 열려 있는 세션 (번호를 고르면 그 탭으로 이동)]
  3  11-21 09:02 · ~/projects
```

Type a number and Orbit takes that session up: in cmux a new workspace opens in the folder the session started in and
runs its resume command; in tmux a new window does; elsewhere you get the command to paste. A session that is still
open is not opened twice: its tab is brought forward. `1 3` opens several, `전부` (or `all`) every listed one that is
not open now. Below the sessions in progress, the list shows the tasks closed in the last 7 days in two more groups,
`[멈춤 · 남은 일이 있는 채 정리됨 …]` (stopped with work left, with the number of open items) and `[완결 · 끝내고 닫힘]`
(complete); a number there takes the task back by handoff: in cmux or tmux a new tab starts a session in its folder
that picks it up, elsewhere the next session you start there does. Anything else typed after the list, or the same
words sent again, goes to the session as usual. A request for work that mentions sessions ("세션 목록 기능 만들어줘")
or words about this very session ("이 세션에서 이어서 해줘") are not taken for the question. In a reopened session, say "이어서 해줘" (continue) to go on with its work.

#### In the pane it was cut off in

cmux brings every pane back after a restart (under its old ID; tmux numbers its panes from `%0` again) but leaves the
agents in them idle, and typing `claude` there starts a new session, so the one the restart cut off in that pane could
only be found again in the list of every session (2026-12-02: after a forced restart, four panes and no way to tell
which session each had run). Orbit now answers for one pane, the first time something starts there after the restart:

```sh
cosmos-orbit here [--host claude|codex] [--json]   # the session the restart cut off in this pane, and its command
cosmos-orbit shell-init --install                  # `claude` / `codex` in such a pane ask first (zsh or bash)
```

```
$ claude
Orbit: 재부팅 전에 이 창에서 하던 Claude Code 세션 (12-02 10:41 마지막 작업) — Ship the PDF app to the stores
이어서 열까요? [Y/n]
```

Yes resumes that session in the folder it started in; no starts afresh, and the new session is not told again. Only a
plain interactive `claude` or `codex` (flags only) asks: a prompt, a subcommand, `--resume`, `-p`, or no terminal
on stdin goes straight to the CLI, and `ORBIT_TAKE_UP=off` turns the question off. `shell-init` without `--install`
prints the function to read first; `--install` keeps the old startup file beside it, `--uninstall` removes the block.
Without the shell function, a new session started in such a pane is told the session the restart cut off there first
in its brief (at its start and its first prompt), with the command that takes it up, in place of a closed task that
only reads alike. Anything started in the pane since the restart means the pane moved on: it is not told again, and
neither is a session that was already open when Orbit was updated.

## When the request changes

Real work keeps growing: a case is added, a feature widens, a rule changes. Every such change has to
revise what "done" means, or the review checks yesterday's task. Orbit makes that a rule instead of
a habit:

1. Each prompt is classified without a model, and **Orbit decides only the clear cases**. A go-ahead
   (`continue`, `진행해`) or a question ("did you update the README?", "잘 반영됐어?") is only
   recorded; a request ("can you also add CSV export?", "fix the login"), a short refusal ("no",
   "안돼") or added scope ("PDF too?") is a **requirement change**: it joins the corrections that bind
   the independent review, and the session gets one short notice, not the whole brief again. Host
   notifications that arrive through the same hook (background tasks, monitors, slash-command echoes)
   are ignored: only a person's words set or change a goal.
   A message that names work without asking for it ("README update?") is **unsure**, and the
   executor — which reads the whole conversation — decides. With no open task Orbit opens a *draft*:
   `done` confirms it, and a draft nobody confirmed closes by itself at the end of the turn when no
   file changed (if files changed, the executor is asked once). Inside a task it is a *possible
   change*: the claim waits for `done --add` or `done --keep`, without a Stop interruption.
   Each such decision is a label, and the labels teach **this installation**: once the executor has
   decided the same ending the same way twice, Orbit classifies it on its own. What one person's
   phrasing turns out to mean stays in that person's store; the code holds the mechanism, never
   anyone's phrases. `cosmos-orbit evolve --reset-learned` forgets it.
2. Until the result and verification goals are revised, a completion claim is refused and the Stop
   hook asks the executor once to revise them. The executor understands the change, so it writes
   the revision:

   ```sh
   cosmos-orbit done TASK_ID --add 'CSV export writes one row per item' \
     --check '["python3","-m","pytest","tests/test_csv.py"]'   # new item + new fixed check
   cosmos-orbit done TASK_ID 'D1 …' 'D2 …'                      # rewrite the executor's own items
   cosmos-orbit done TASK_ID --keep                              # the current items already cover it
   ```

3. Fixed checks can only be added, never replaced or removed. Definitions the user fixed can be
   extended with `--add` but not rewritten by the executor. The number of items is never a reason to
   refuse a revision; twelve still to prove is a guide (see below).

   **The goal stays; the list moves.** In an attached session the list is a living checklist:

   - IDs are permanent. `--add` issues the next number; a rewrite keeps an ID only for an item
     repeated word for word, and a reworded item gets a new ID (an ID never comes to mean a different
     item, so evidence stays with what it proved).
   - What a review finds met is **closed**: it leaves the open list, keeps the review's evidence, and is
     not judged again. The reviewer still sees every closed item and reopens one, with an observation,
     when it no longer holds. Only a clean review closes (nothing moved under it: no request waiting,
     no change by the task's own session during it); a reopen always applies.
   - Narrowing is reviewed. `--replace D3 'new text'` supersedes an item; a rewrite that leaves one out
     supersedes it; `--drop D3 --because '…'` withdraws one the user no longer wants. Each withdrawal is
     kept with the user's own words as Orbit recorded them and is judged by the next review like an open
     item: met accepts it, unmet puts the obligation back, unclear blocks completion.
   - `--goal '…'` restates the current objective in one line. The original request never changes and
     still binds. `--drop` and `--goal` are accepted only while a change the user typed is pending.
   - The brief shows `CLOSED n · ✔ met D1 D2 … · − D5 dropped · ↪ D3→D9`, `OPEN: none` once every item
     is closed (G0 and the fixed checks remain), and `handoff --write` lists the closed items.
   - Evidence commands (`evidence --command`) run by Orbit on the host reach the reviewer as host
     observations (argv, exit code, time, output); notes and file fingerprints stay claims.
   - The list has a guide, not a limit: 12 items still to prove, 24 open in all. A revision that grows
     the list past either number is saved like any other, and the command says so once (`warning` in its
     JSON, and on stderr) with the three ways to shorten the list: record a command Orbit runs for
     finished items, merge items that test the same behaviour, or supersede one with `--replace`. An
     item the latest review found met, or whose latest command evidence Orbit ran and saw pass (or a
     file in the workspace), stays open (and is reviewed) but does not count as still to prove; a note
     alone still counts. Both numbers were limits until 2026-11-20: a ledger holding 41 open items
     refused every new one, and a session replaced one of its own items with the user's new request to
     get it recorded.
   - The list is settled in the claim itself: `claim <task> --summary '…' --keep 'why the items still
     cover it'` or `--add 'D…'` (repeatable). The claim also names items only a note backs, since the
     reviewer cannot see this machine; record a command Orbit runs for them.
   - A `codex exec` run that a Claude Code session launched (Codex writes `source: exec` in its own
     transcript, and the run carries the Claude session's marks) is that session's sub-task and gets no
     task of its own; `ORBIT=on` still attaches it. A Codex pane a person opens is never affected; a
     `codex exec` a person runs by hand from such a shell looks the same and is logged in hooks.log.
     The other way round, a `claude -p` run a Codex session launched (Claude Code tells its hooks
     `CLAUDE_CODE_ENTRYPOINT=sdk-cli`, and the run carries the Codex session's `CODEX_THREAD_ID`) is that Codex
     session's helper: no task, and it never takes the Codex pane, so the Codex session is still found there
     when its turn ends. A Claude Code a person opens from a Codex shell (`cli`) attaches as before.
4. Every revision is kept with its number, time, origin, reason and what it added; the brief shows
   `DONE (rev N)`, and the dashboard lists the revisions.
5. A change that arrives while the review runs is queued, not lost; a verified verdict then reopens
   the work as `requirements_changed` instead of closing it.
6. Files that change while the review runs, in a folder other sessions share, do not throw the verdict
   away: unless the task's own session called a tool after the review began (read from its own
   transcript or rollout), the changes are someone else's and the verdict stands. The turn that claimed
   ends with a Stop after the review began, and that Stop alone is not work (measured 2026-11-06 in a
   real cmux Codex pane: before this, such a verdict was filed under the session's own changes, so a pass
   would have been dropped with "claim again"). Without a readable transcript any hook counts.

   To tell what moved, Orbit fingerprints the workspace at each claim by reading every tracked and visible untracked
   file. An untracked file inside a build cache is hashed by its size and modification time instead: a change there
   still moves the fingerprint, and nothing is read. A cache is found by the marks the tools leave: a `CACHEDIR.TAG`
   that starts with its signature, a folder named `*.noindex`, and the folder holding one (Xcode's derived data).
   Tracked files are always read, and a tree without a cache keeps the fingerprint it had. Measured 2026-11-23: an
   Xcode derived-data folder left in the workspace (31 GB, 112,843 untracked files) made each fingerprint take 1 to 2.5
   minutes and raised the load to 61 on 12 cores, until the machine stopped answering and was restarted.

Unattended work follows the same rule: a correction marks the definitions stale, the executor's next
response proposes the revised set, and Orbit adopts it as a new revision. A completion claim made
while the definitions are still stale goes back to the executor instead of to the review.

## Self-evolution agent: Orbit improves itself, without making the code personal

Orbit has a built-in evolution agent. It watches for things that went wrong in Orbit itself and improves
in two layers, kept apart on purpose: what one person's use teaches stays on that person's machine as
data, and only general fixes can reach the public code.

**The personal layer is always on and never leaves your machine.** What your usage teaches is learned
from your own store and applied automatically: how you phrase a question versus a request (once the
executor has decided the same ending the same way twice, Orbit classifies it on its own) and where your
sessions should hand off. `cosmos-orbit evolve` shows it; `cosmos-orbit evolve --reset-learned` forgets
it. None of it is ever written into the code.

**The public layer is off by default; a maintainer turns it on.** It fixes repeated *defects of Orbit*,
never preferences:

| Signal (read from the ledger and `hooks.log`) | Becomes a candidate after |
|---|---|
| A hook the CLI rejected or that raised (the host shows only a usage line) | 1 occurrence |
| A provider call that failed (`needs_input` with `provider_failure`) | 2 occurrences |
| A review that rejected the verifier's own output (`verifier_rejected`) | 2 occurrences |
| A ledger someone had to correct by hand (`ledger_corrected`) | 2 occurrences |

Signals are anonymised before anything else sees them: home paths, e-mail addresses, ids and non-ASCII
text are replaced, and repeated digits are folded, so a candidate is a defect class, not a record of
your work. A hook that sees a due candidate starts one background run; runs never overlap.

One run, step by step:

1. A fresh worktree of the upstream repository at the latest `origin/main`.
2. An agent (Claude Code, with Orbit switched off for its own session) writes a failing check first,
   `tests/verify_<name>.py` built from synthetic data, then the smallest general fix. If the right fix
   is really a value or a word list tuned to one person, it answers *not a code defect* and stops.
3. Four gates, all of which must pass:
   1. **Checks:** every check passes in the worktree, and a new check fails on the base commit (it
      really captures the defect).
   2. **No personal traces:** no added line carries the user's home, name, host, addresses, ids,
      workspace paths or four words in a row from their own prompts.
   3. **No vocabulary in code:** added lines are plain ASCII. Words people use belong to the personal
      layer, as learned data.
   4. **Generality:** a fresh, read-only reviewer judges the change useful to any user, with any
      language and projects, and free of regressions.
4. The outcome depends on the mode: `propose` keeps the gated commit as a local `evolve/<candidate>`
   branch with a report; `merge` pushes it to `main` and reinstalls Orbit from the merged tree. A
   change that fails any gate is never pushed, and nothing is installed.

A candidate is tried again only when it occurs again after an attempt, at most three times, and a
fixed defect that comes back reopens its candidate. Turning the public layer on counts only what happens
from then on: defects people already fixed by hand are not candidates.

```sh
cosmos-orbit evolve                                            # mode, personal layer, candidates, recent runs
cosmos-orbit evolve --mode propose --repo ~/src/cosmos-orbit   # gated fixes kept as local branches + reports
cosmos-orbit evolve --mode merge --repo ~/src/cosmos-orbit     # maintainers: gated fixes pushed and installed
cosmos-orbit evolve --run                                      # one attempt now
cosmos-orbit evolve --mode local                               # back to learning only
```

Where it keeps its records, all under the Orbit home (`~/.local/share/local-harness` by default):
`hooks.log` (the signals), `evolve.log` (each background run), `evolve/<candidate>.md` (proposals) and the
ledger events `evolution_merged`, `evolution_proposed` and `evolution_rejected` with every gate's result.

## A question holds only what it is about

Measured 2026-11-30 to 12-07 (34 tasks): 86 stops waited for the user, and each time the whole task waited, though
other items could go on. One Codex task asked the same live-device question 7 times between pieces of feature work,
and the user typed "왜 하다가 멈춰 있는 거야?". So a question now names the items that need its answer:

    cosmos-orbit claim <task> --question 'Which bucket name?' --blocks D3     # D1, D2 go on; the user is told now
    cosmos-orbit claim <task> --question 'Postgres or MySQL?' --blocks all    # nothing can go on: the task waits

Without `--blocks` the command refuses and lists the open items, so the choice is made each time. While the answer
is pending, the manager and the Stop guard send the session back to the other items, and the brief marks the question
"asked: do not ask again". The task waits only when every item left needs the answer. The user's next message
settles the question and frees the items it held.

## Every question in one place, and the work keeps moving

- `cosmos-orbit asks` lists every question waiting for you across sessions: where, since when, the items it holds,
  and whether the rest of that task goes on meanwhile (`--json` too). A question asked again in other words is not
  stacked: it is counted, and the session is told it was already asked.
- A question is told the moment it is recorded (the session's terminal or the desktop, and the voice when it is on),
  and again by the patrol while it waits.
- Every instruction a stopped session gets carries its progress: `3/7 proven`, the items waiting for your answer
  (⏸) and `NEXT ITEM: D4 …`.
- A session follows the task whose ledger it writes (`done`, `evidence`, `claim`). Measured 2026-12-07 11:37: a
  session bound to a task waiting for the user worked on a new one and was let stop with that one's items open. A
  request it typed into the waiting task then leaves it, and that task waits on its question again.
- The patrol and the supervisor wake an idle session under memory pressure "warn" (heavy commands keep a fifth of the memory back); only
  "critical" or a nearly full disk holds them back. This Mac read "warn" through the working day, and in the seven
  days before, the patrol continued no session. Why a session was not continued is recorded (`patrol_outcome`), and
  a task with work left and no session is told once.
- Past the handoff point, a session is told to end its turn only where Orbit starts the fresh context itself.
  Elsewhere it records a checkpoint and keeps working, and the host's own compaction carries it on. Before, it was
  told to end the turn and then sat waiting for /clear.
- Codex Desktop's own requests (the suggested next message, the "what can Codex do here" suggestions) open no task.

## Background at a stop (follow-up)

Working with Claude and Codex, a person can miss what an explanation means and then decide on a guess. When a task
stops to ask the user, or its review verifies it, the executor may name the concepts that stop rests on:

    cosmos-orbit claim <task> --summary '…' --question 'A or B?' --blocks all \
      --concept 'launch at login | macOS starts a program when you log in | Orbit is handed to launchd | A needs no restart'

Orbit then shows **one line** at the stop, at most three concepts, once: `배경 · ① launch at login — "팔로업 1"`.
Nothing more appears unless the user asks, in the chat:

| Type | What happens |
|---|---|
| `팔로업` / `followup` | the list of this stop's cards |
| `팔로업 1` / `followup 1` | card 1: what it is, where it is in this work, what it changes (three sentences) |
| `팔로업 1 근거` / `followup 1 source` | the card's full reference (long paths are shortened in the card) |
| `이건 알아 1` / `known 1` | hide that concept's basics in `auto`; `팔로업 복원 1` brings it back |
| `팔로업 끄기 · 자동 · 항상` | mode `off` · `auto` (default: concepts not hidden; none → silent) · `always` (hidden ones too) |
| `닫기` / `close` | only while background is on screen (until your next own words): closes it |

Asking for background never moves the task: Orbit answers these itself and blocks the prompt, so the pending question,
the completion items and the review stay as they were, and no turn runs. Orbit never guesses that a person knows a
concept; only "known" hides one. The same commands exist as `cosmos-orbit followup [N] [--known N] [--restore X]
[--mode off|auto|always [--here]]`. A completion line waits for the verified review, not the claim; a review that
ends after the session's last stop carries the line in its "verified" notice. Each claim starts its stop's cards
afresh, so a new question never shows the last one's background.

## Context and mid-task handoff

A session re-reads its whole context on every turn, cached or not, and long contexts also dilute
the model's attention. Orbit measures each session's context from the host's own transcript (Claude
Code) or rollout (Codex) and hands the work over to a fresh session at a measured point:

1. The hooks read the current context size on every event. No model is called.
2. When a session reaches the **handoff point** (Claude Code 300k, Codex 250k by default) and has grown at least 60k
   since it started, the brief says so, and at the end of that turn the Stop hook asks the executor
   once for a short checkpoint: the next concrete step and what the ledger cannot know.

   ```sh
   cosmos-orbit checkpoint TASK_ID --next 'Write tests/test_mod.py for main()' \
     --notes 'mod.py extracted; app.py still imports nothing' --file mod.py \
     --now 'D3 open: tests for main() next' --keep 'never change the printed output' \
     --shift '11-14 → test coverage (before: module split → met D1 D2)'
   ```

   Every checkpoint also rewrites the **handoff summary**, so a long task is not replayed from its
   first prompt at every handoff. The Stop hook shows the previous summary and what is new since
   (requests, corrections, closed items with their result, verdicts), and the session writes it again
   in three bounded sections: `--now` (the current goal, what remains, the next step), `--keep` (a
   decision, rule or constraint that still holds, whatever its age) and `--shift` (where the subject
   changed, the earlier subject as goal → result). Orbit checks it without a model call: a keep item
   of the previous summary that the new one left out is carried over and named (`--retire K2` lets it
   go), a request that shares little with the ones before it is offered as a subject change, and each
   section has a size limit. A session that writes no summary gets one built from the ledger: open
   items and the latest request as now, the user's prohibitions (oldest first) as keep, detected
   subject changes as shifts. The fresh session's brief leads with this summary (`NOW`, `KEEP`,
   `SHIFTS`) and lists only the corrections made after it; everything else stays in the ledger
   (`status`, `handoff --write`). When the brief is full, the least important lines give way first
   (earlier prompts, recent prompts, closed items), never the current focus. Measured on the six
   longest real tasks (9-10 checkpoints, 25-58 corrections): the user's prohibitions in the brief went
   from 1 of 6 to 6 of 6, and subject changes are marked in the 4 tasks that had them.

3. The next Stop tells you once. **A hook cannot clear its own session** (neither host offers that),
   so the handoff ends one of three ways:
   - **You type `/clear`** (Claude Code) or `/new` (Codex). The fresh session takes the task over and
     starts with the brief, the checkpoint and a note to open only the files it needs and not to
     repeat finished work. Nothing to copy, nothing written by hand; the ledger records the rotation.
   - **The host compacts the session itself.** The PreCompact hook writes a checkpoint from the
     ledger when the executor wrote none, the full brief returns after compaction, and the handoff
     is closed: the session is measured again from its compacted size and told again only when it
     grows past the point once more.
   - **Orbit types it (auto mode, the default).** In cmux or tmux something can type into the session's
     pane. In auto mode (`cosmos-orbit context auto`), your next request after the checkpoint is held back and
     carried in the ledger, Orbit types `/clear` and one fixed line into the pane, and the fresh
     session takes the task over and runs that request from its brief: nothing to retype. A
     question is still answered in place (it needs the answer you just read); the next request
     hands off. Claude Code and Codex, only in cmux or tmux; elsewhere Orbit tells you, as above.
     `cosmos-orbit context tell` goes back to telling. A session that stops at its handoff with work left is
     not left waiting: the fresh context starts by itself once its answer has been read. When it waits for your
     answer to a question asked earlier, the handoff notice names that question, so a stop is never just
     "type /clear to continue".

     **Background handoff in Claude Code (optional mod, measured 2026-11-05).** With Orbit's mod loaded, Claude
     Code clears the session and submits the carry line itself, through its own API: nothing is typed into the
     terminal, which shows only the `/clear`, the carry line and two short notices (handing off; a fresh session
     took the task over), and it works in any terminal, not only cmux or tmux. Orbit still decides: its prompt
     hook blocks the request and carries it; the mod acts only on that block and only after it took the handoff
     (`cosmos-orbit handoff-claim`), so exactly one of the mod and the typist acts. The typist waits three
     seconds for the mod, then types as before; without the mod there is no wait. The mod also takes your blocked
     request out of the input, where Claude Code puts it back (left there, one Enter would run it twice), and
     nothing else that stands there. After the clear it
     submits the carry line only once a fresh session took the task over (`handoff-claim --taken-over TASK`,
     polled up to 20 s); otherwise it submits nothing and says so, and the request stays carried. When either goes
     wrong (Claude Code refuses the `/clear`, or no fresh session takes over), the mod reports it at once with its
     reason (`cosmos-orbit handoff-claim --session S --failed REASON`), so the next attempt need not wait for the
     typist's 25 s timeout. A fresh session
     that starts outside any repository (the host was launched in a folder holding many, and the agent had cd'd
     into one) still takes over the handoff waiting in its own pane, and a bound session keeps its task while its
     shell is outside a repository (2026-11-07: four handoffs had failed this way). Measured end to
     end in tmux (Claude Code 2.1.318): the mod took the handoff 0.5 s after the block, the fresh session took the
     task over 0.4 s later and ran the carried request; the input was empty. Enable it for every session by
     adding the folder `install.sh` copies (`~/.local/share/local-harness-app/claude-mod`) to
     `CLAUDE_CODE_PLUGIN_DIRS` in the `env` block of `~/.claude/settings.json`, or for one session with
     `claude --plugin-dir <that folder>`. `cosmos-orbit context background off` makes Orbit ignore the mod (it
     hands off by typing, as without it); `cosmos-orbit context background on` turns it back on, and
     `cosmos-orbit context background` shows the switch.

     **Codex (codex-cli 0.166, measured in tmux 2026-11-05).** Codex keeps the prompt hook's block, and the
     blocked request does not come back into the input, so nothing is emptied. Orbit types `/new`, answers
     "Where should the new conversation run?" with Enter (the current worktree), and types the carry line only
     once the screen shows a fresh conversation (its logo above an empty input); the fresh session's hooks run
     when that line is submitted, and the takeover is confirmed after it. Text and an Enter that follows at once
     are read as a paste, so Enter comes after a pause (and once more if the line is still in the input). Codex
     can run hooks in its app-server daemon, which reports the pane the first Codex of that home started in, so
     the pane is confirmed by its screen (the block of this request) before anything is typed; when it is not
     the reported pane and exactly one other pane (tmux) or terminal surface (cmux, every window and workspace)
     shows it, that one is used, otherwise nothing is typed and you are told. Measured end to end: the request
     was blocked, `/new` and the question answered, the fresh Codex session took the task over 7 seconds later
     and did the carried request.

     **Codex in cmux (measured 2026-11-06 in a real cmux Codex pane).** cmux `read-screen` returns only the
     bottom rows it is asked for, while tmux `capture-pane` returns the whole pane; in a tall pane Codex's logo
     sat above the bottom 14 rows, so the fresh conversation never looked fresh and the handoff gave up after
     `/new`. Orbit reads the whole visible screen in both terminals. Measured after that: the request was
     blocked, `/new` and the question answered, and the fresh Codex session took the task over 6 seconds later
     and ran the carried request, nothing typed by hand.

     **Codex with subagents (codex-cli 0.172, measured 2026-11-28).** A request the hook blocks still opens a
     turn when the session's subagents have messages waiting; Codex then refuses `/new` ("'/new' is disabled
     while a task is in progress"). Orbit sees the refusal or the running turn right after `/new`, records the
     attempt as failed with that reason, and tries again when that turn ends (three attempts in all). Helpers
     the session ran with `claude -p` no longer take its pane, which had made the handoff at the end of the
     turn skip the session as replaced.

     **Measured on a real session (Claude Code 2.1, cmux, 2026-11-04): the request typed after the
     checkpoint was held, `/clear` typed, and the fresh session in the same pane took the task over 2
     seconds later and ran the request from its brief.** Three rules came from the first real runs:
     the input is emptied first, because a prompt the hook blocked comes back into the input line
     (cmux receives ctrl+u only as the raw byte, one press per line); only the session in the same
     pane may take the handoff; and the carry line is typed only after that takeover, so it can never
     land in the old session.

     **Never during a turn (2026-11-05).** A request typed while the session is still working goes
     into that turn; the handoff waits for the first request after the turn ends. (Before, the
     request was held, `/clear` waited in the host's input queue, and it ran four minutes later,
     unannounced, when the turn ended.) If an automatic `/clear` fails anyway, the request is done
     exactly once: by the old session if it runs another turn (its brief shows `HELD REQUEST`), or by
     the fresh session after your `/clear`, into which Orbit then types the carry line itself once
     its input line is empty.

     **Nor in a turn no hook announced (2026-12-23).** A teammate's message, and at times a background task's
     notification, starts a turn in Claude Code without a prompt hook, so Orbit took the session for idle: seven
     handoffs failed in two days, and one request reached its session 90 seconds late. Now the end of the transcript is
     read when a prompt arrives, and a turn that began after the last stop counts as one: your message goes into it at
     once and the handoff waits. A notification or a teammate's message that arrives while a handoff is under way
     starts no turn in the old session; it goes along with your request (a long one is kept whole in the task's folder,
     and its path travels). And `/clear` is not sent into a working session, by the mod or by the typist (a teammate's
     message starts its turn past the mod as well): the attempt ends there and what it held goes back to that session, your
     request in your own words: into the running turn, or, when Claude Code keeps it until the turn ends, into the
     handoff that then starts. Without the mod, a held message that is not
     yours comes with that session's next prompt instead. Replayed on the 109 handoffs of three weeks whose
     prompt was held at an idle input: none is taken for a running turn.

     **Never over what you are writing (2026-12-23).** That day a helper's message reached an idle 332k session while
     the user was putting an answer together; Orbit handed off on it, and the answer was erased with the input. Now:

     - *While you type.* A message you did not send (a helper's, another session's, a plugin's, a schedule's) starts no
       handoff while your input holds a draft, past the ceiling too: it goes through as usual, the ledger records
       `handoff_deferred` with "the user is typing", a toast says so once a handoff waits, and your own next message
       hands off and is carried.
     - *While you speak.* Nothing starts, your own request included (`handoff_deferred`, "the user is dictating"): a
       request a hook blocks comes back into the input, and that ends Claude Code's dictation, so the words after it
       would be lost. Known from the microphone running for this session's process, from the voice signs the pane
       shows (the input is still empty for a second or two after you begin), and from Orbit's own `listen` while it
       records one turn and writes it down; a conversation left open (`continuous`, `pinned`) holds nothing back.
       The supervisor and the typist ask the same, in Codex too, since what Orbit hears is typed where the keyboard is.
     - *Words you leave alone.* After two minutes without a change in the input, the handoff that waits goes ahead
       and your draft goes along: `/clear` leaves the input as it is, so the draft stands in the fresh session's
       input, unsent, while the work continues there. Only when everything else is ready too: the turn is over, the
       answer has been on screen for its reading time and asks you nothing, no review runs. It needs the mod and cmux
       or tmux; Codex waits for you.
     - *Once a handoff has started.* What you type goes along. The mod takes only your returned request out of the
       input, and not while you speak; a message you send before it could goes without that request. Before it writes
       over an input that holds more than the request, it saves the text to `drafts/` in Orbit's home (private, the
       newest twenty), and should a later `/clear` empty the input, the draft is put back.

     The mod reads the input itself (0.1 ms) and starts a process (`cosmos-orbit handoff-claim --session S` with
     `--typing`, `--speaking` or `--still`) only when it holds a draft or a returned request; without the mod, Orbit
     reads the pane. The typist presses no ctrl+u after a message you did not send, and looks at the pane once more
     before each of its two lines: when it sees your words or your voice there, it presses nothing, the attempt counts
     as failed, and the message goes with the next one. After your own request it presses ctrl+u only when the input is
     seen to hold that request and nothing else (a paste is compared as its chip); a request taller than the pane, or a
     pane it cannot read, is left alone. It presses as often as the rows on the screen need, in one write (up to 20 at a
     time), and reads the input again before every write and before each Enter: what you type meanwhile stays where it
     is, and nothing is sent with it. Measured in Claude Code 2.1.355 (tmux; cmux with a fake terminal only). What it
     cannot tell: a character typed in the instant between a reading and the write that follows it, about 10 ms (longer
     when the host is slow to draw), once when the request is erased and once before each Enter. In 60 live trials that
     began to type 20 characters just as the typist worked, 10 of 1200 characters were lost (193 before this), at most
     one in a trial but for one; `/clear` entered by hand loses one the same way in 5 of 60.

     **A failed attempt is tried again (2026-11-24).** One automatic `/clear` that did not take effect used to
     leave the session asking you for `/clear` at every stop, until it had grown to 778k (point 300k). Now Orbit
     tries again at the session's next stop with work left or at your next request, at most 3 attempts in all;
     after the third, the brief has the session ask you to type `/clear`. Where there is a terminal to type into
     (cmux, tmux) the retry types `/clear` itself instead of leaving it to the mod, whose attempt is the one that
     failed. A request the
     failed attempt carried and no session received goes with the retry, ahead of the new one. A message that reaches
     the session while an automatic handoff is under way (started in the last 45 s) is blocked and goes with the
     handoff as well, nothing to retype: that day a queued teammate message ran a turn 75 ms after the blocked
     request, and the mod's `/clear` never took effect.

   When a fresh Claude Code session took the task over (after your `/clear` or Orbit's), its first prompt (the carry
   line or your own) shows once which task it took over, how large the previous conversation was, the checkpoint it
   starts from and the request carried with it, or that nothing was carried. It comes with the first prompt because
   Claude Code does not show a SessionStart message after `/clear` and does show a prompt hook's (measured on Claude
   Code 2.1.331). Before, the screen after `/clear` showed only the carry line, or nothing at all after a `/clear`
   typed by hand, and whether the handoff had worked could not be seen (2026-11-24).
4. An open handoff that nobody took **expires after 12 hours** and closes on compaction, so it can
   never hand a task to an unrelated session opened later in the same folder. When several are open
   in one folder, **the pane decides**: a fresh session takes the handoff Orbit typed `/clear` for in
   its own pane first, and never one whose session is still working in another pane (it becomes
   available once that session ends). Time only orders what is left. **A takeover nobody used is
   released too**: a session that took a task over at its start, ran no turn for it, and gets its
   first request more than 12 hours later does not fold that request into the task; the request
   starts its own task, and the old task keeps its checkpoint without an open invitation (2026-11-05:
   a pane left idle overnight after a takeover received the next morning's unrelated work, which was
   recorded as corrections of the old task and handed off under its goal).
5. Unattended work does the same without you: past the point, the next executor turn starts a
   fresh native session from a ledger packet (goal, corrections, checklist, last verdict without
   tool traces, remaining work, changed files). No extra model call writes the handoff.

### During a turn, and the ceiling

Measured 2026-11-18: the point was 300k and a Claude Code session was handed over at 677k. One 65-minute turn grew
it from 185k to 511k while Orbit measured only at prompts and Stops (its checkpoint recorded the stale 185k), and
afterwards every chance was postponed by a rule with its own reason: a question, the independent review, an unsure
prompt, prompts typed mid-turn, an unprocessed request change at the Stop. Each rule postponed; none closed. Two
additions, each with its own off switch:

- **The notice during a turn (`midturn`, on by default).** The PreToolUse hook (shell calls, the one `offload` uses)
  reads the conversation's size from the transcript at each call. Past the handoff point it records that size in the
  ledger and tells the model once: finish the step in hand, `cosmos-orbit checkpoint …`, end the turn; again every
  50k of growth, and once more, firmer, at the ceiling. The checkpoint then carries the size measured mid-turn, so
  the Stop that ends the turn finds the handoff ready instead of asking for another one. Silent for a subagent's
  call, when Orbit or handoff is off here, for a session without a task, below the point; below the lowest point the
  settings allow it opens no store (measured 2026-11-19 against the previous version, interleaved: 58 ms against
  61 ms median for a call below the point with a 3 MB transcript, within noise).
  Over 80 recent transcripts the conversation grew at most 64k between two shell calls (p99 15k), so the hook stays
  on shell calls. `midturn block` (opt-in) refuses every shell call past the ceiling except Orbit's own commands
  (`checkpoint`, `claim`, `evidence`, `done`, …); `ORBIT_HANDOFF_MIDTURN=off` before a command lets it run.
- **The ceiling (built in: 1.5× the session's point, 300k → 450k; or a token count; or off).** Past it nothing
  waits for a better moment: in auto mode the first prompt at an idle input line hands off whatever it is — a question
  or an unsure message too, carried word for word with the end of the last answer (up to 3,000 characters), which the
  fresh session receives in full beside its brief; a missing checkpoint is written by Orbit from the ledger; and a
  request change at the Stop no longer sends the session back to work: it stays pending, and the fresh session's
  first Stop asks for the revision. Two waits stay, on purpose: a prompt typed during a turn still goes into that turn
  (the handoff takes the first prompt after it; the notice above is what ends the turn), and the supervisor still
  waits for a running review, which holds the task for its whole run, so a fresh session could not take the task
  over before it ends (after the verdict, unfinished work hands off at once, as before).

- **The name stays (`title`, on by default; Claude Code).** A handoff starts a new session: `/clear` gives it a new
  session id, and Claude Code names a session after its first prompt and shows the name as the terminal's title (cmux
  puts it on the tab). That first prompt is the line Orbit submits, so the fresh session used to be called
  "Orbit 이전 요청 이어서" whatever the pane was called before (measured 2026-11-19: 11 of the 14 latest sessions of
  one folder). Now the prompt hook answers that line with the name the leaving session had — the title the user gave
  it (`/rename`) or an earlier handoff carried, else the one Claude Code generated from the user's own first prompt —
  and Claude Code keeps it as the session's title. A session that began with Orbit's line and was never named has
  nothing to hand on; the sessions the task had before it are asked instead. Nothing found: Claude Code names the
  session as before, and one `/rename` settles it for every handoff after. `cosmos-orbit context title off` turns it
  off (`--session`, `--global`, `ORBIT_HANDOFF_TITLE=off`). Codex takes no title from a hook.

- **Teammates (Claude Code).** A session's named subagents (teammates, started with the Agent tool) are not attached
  sessions, so nothing handed them off: measured 2026-11-23, they worked on at 450–610k, at most 700–800k, while the
  session itself was handed off at 300k. Orbit now reads each teammate's own transcript
  (`<session>/subagents/agent-<id>.jsonl`, the size of its latest request). Past the point (built in: the host's
  handoff point; `cosmos-orbit context teammates 300k|off|reset`, settings.json `handoff.teammates`) the lead's
  prompt brief and its next shell call carry one line — each teammate past it, its size, and what to do: when it has
  finished the step in hand, have it write a handoff note and replace it with a new teammate given only that note —
  once, and again after 100k of growth. The teammate itself is told at its own shell calls (the hook's input carries
  its `agent_id`): finish the step, write the note (what it did · code locations · branch · open PRs · what
  remains), send its path to the lead and ask to be replaced. A teammate that left its team (Claude Code's
  `teams/<team>/config.json`), was started again under the same name, or, with no team to ask, wrote nothing for 30
  minutes is not counted; a size that cannot be read is unknown, never past anything. Advice only, nothing refused.
  `cosmos-orbit context teammates` shows the point and this session's teammates as measured.
- **Subagents (Claude Code): at most 5 at once per session.** A subagent is a new conversation: one asked only to reply
  "OK" used 26,314 tokens (Claude Code 2.1.331, 2026-11-24). Orbit's PreToolUse hook also takes the Agent call: it
  counts the session's running subagents from the folder Claude Code writes beside the transcript
  (`subagents/agent-<id>.meta.json`: the call's toolUseId, and "finished" once an anonymous subagent returned; a
  teammate while its team lists it), and refuses the call past the limit with the reason — how many run, which, and to
  wait or do the step in the session's own conversation. Parallel calls are counted one at a time (their hooks run
  together). Every start, refusal and end is recorded on the session's task, and each session is told when it starts to
  keep the work in its own conversation unless it cannot. `cosmos-orbit context subagents 5|off|reset`
  (settings.json `subagents.max`); without a value it shows the limit and this session's subagents. After updating,
  run `cosmos-orbit hooks install` once: an entry that hears only Bash is reported outdated.
- **Subagents stopped at the usage limit (Claude Code).** At the limit every subagent of the session stops with it; its
  transcript ends on the host's limit line. A subagent runs on its session's account, so once the session answers again
  (another account, or the reset) it can go on there — but only when sent a message, and after an account switched from
  outside the session or a restart its name no longer reaches it ("No agent named … is reachable") while its agent id
  resumes it with its whole conversation (measured 2026-11-24). So each prompt that goes on carries the list — the
  subagents whose transcript ends on that line and have not run since, none whose name was started again — with the call
  that resumes each: `SendMessage({to: "<agentId>", …})`, at most 3 prompts per stop. `cosmos-orbit context subagents
  --session` shows them (`stopped_at_limit`).

| Scope | Set | Off | Show |
|---|---|---|---|
| This session (default) | `cosmos-orbit context ceiling 500k` · `cosmos-orbit context midturn block` | `cosmos-orbit context ceiling off` · `cosmos-orbit context midturn off` | `cosmos-orbit context` |
| Another session | `… --session ID` | `… off --session ID` | `cosmos-orbit context --session ID` |
| Every session | `… --global` (settings.json `handoff.ceiling`, `handoff.midturn`) | `… off --global` | `cosmos-orbit settings` |
| One terminal | `export ORBIT_HANDOFF_CEILING=2x` · `export ORBIT_HANDOFF_MIDTURN=block` | `=off` | `cosmos-orbit context` |

Precedence, as for offload: this session → the terminal → every session → built in. `reset` removes a value at its
scope. A hand-edited value the file cannot hold is ignored and named by `cosmos-orbit context`.

Why 350k: replaying 99 real Claude Code sessions from the author's last 14 days (median start 78k,
median peak 506k) with a handoff at 200k saved 31–51% of cost-equivalent tokens (input ×1, cache
write ×1.25, cache read ×0.1) whether a fresh session had to re-read 15k or 80k tokens of files; 42
Codex sessions saved 9–23%. Lower points thrashed when re-reading was heavy (150k: −286% at 80k).
Replayed again on 113 Claude Code sessions (2026-11-04), 350k still saved 32–38% while handing off
3–6× less often than 200k (150–177 handoffs instead of 444–1,075): a few points of saving traded for
far fewer interruptions, so 350k is the built-in default. Measure your own sessions before changing it:

```sh
python3 scripts/measure_context_growth.py --days 14
```

The handoff point follows the same three scopes as the on/off switch:

| Scope | Set | Off | Show |
|---|---|---|---|
| Every project | `cosmos-orbit context 400k --global` | `cosmos-orbit context off --global` | `cosmos-orbit settings` |
| One host (Claude Code or Codex) | `cosmos-orbit context 300k --host codex` | `cosmos-orbit context off --host codex` | `cosmos-orbit context` |
| One project | `cosmos-orbit context 250k` | `cosmos-orbit context off` | `cosmos-orbit context` |
| One terminal session | `export ORBIT_HANDOFF_AT=250k` | `export ORBIT_HANDOFF_AT=off` | `cosmos-orbit context` |
| Who types `/clear` | `cosmos-orbit context auto` (default; cmux, tmux) | `cosmos-orbit context tell` | `cosmos-orbit context` |

Each host has its own built-in point: **Claude Code 300k, Codex 250k**. Precedence: terminal → project →
host → every project → the host's built-in point. A Codex session is further capped at 80% of the window
Codex reports (258,400 → 206,720): Codex compacts by itself at 235–246k (50 compactions measured), so a
higher point would never be reached. A Claude Code session is capped at 300k for the same reason: its
transcript carries no window, but Claude Code compacts by itself at 357–375k (13 compactions past 350k,
2026-11-10..14), and the handoff starts only after a turn ends, so at 350k the host compacted first 13 times
while Orbit handed off 5. `cosmos-orbit context` shows each host's point and what each host applies.

`cosmos-orbit context on` sets the built-in point explicitly; `cosmos-orbit context reset [--global | --host H]`
removes a stored point so the next scope applies again. Unattended tasks take the point at creation;
`--context-budget TOKENS` overrides it for one task. Measurement continues when handoff is off.

**The settings file.** Every stored point and the mode live in one file, `settings.json` in Orbit's
home (`~/.local/share/local-harness/settings.json`, or `$HARNESS_HOME/settings.json`). The commands
above write it; you can also edit it by hand, and the change applies at the next hook event, with no
restart. Values are token counts or the same words the command takes (`"350k"`, `"off"`):

```json
{
  "handoff": {
    "at": 350000,
    "mode": "auto",
    "projects": { "/path/to/repo": "250k" }
  }
}
```

`cosmos-orbit context` shows the file's path and any value it had to ignore. A file that is not valid
JSON is never overwritten: the hooks fall back to the built-in point and the command asks you to fix
it. Points stored by an earlier version (in the ledger database) move into the file once, by
themselves.

## Test runs outside the conversation: offload

Every tool call re-reads the whole conversation. On one measured Claude Code session (2026-11-18), 55 of 133
requests (41%) were test runs or waits for them, each re-reading about 400k tokens: 45% of all the tokens it
re-read. A test suite's verdict needs no model at all, so Orbit runs it and gives back only a summary:

```sh
cosmos-orbit offload run -- python3 -m pytest -q          # argv after --
cosmos-orbit offload run --shell 'for f in tests/verify_*.py; do python3 "$f" < /dev/null; done'
cosmos-orbit offload run --timeout 600 --label unit --cwd ../api -- go test ./...
```

```
offload[unit]: FAIL exit=1 in 42.1s - 212 passed, 2 failed (pytest)
failing:
  FAILED tests/test_a.py::test_x - AssertionError: assert 1 == 2
  FAILED tests/test_b.py::test_y - KeyError: 'k'
log: ~/.local/share/local-harness/offload/20261118-101500-4242-unit.log (5,310 lines, 412,977 bytes) - kept out of the conversation
```

The summary is at most 40 lines and 3,000 characters however large the output: the verdict, the exit code, the
totals Orbit recognises (pytest, unittest, Go, Cargo, Jest, Vitest, TAP and this repository's `tests/verify_*.py`),
up to 15 failing lines, or the last 15 lines when it recognises none. The full output goes to `<home>/offload/` (the
newest 200 logs are kept). The exit code is the command's own (124 after `--timeout`, which ends the whole process
group), so `&&` chains keep working. When the session has an Orbit task, the run is one `offload_run` event in its
ledger; none is created when it has none. When the results need reading, a subagent on a cheaper model can run the
same command and return only its conclusion.

**The hook.** `cosmos-orbit hooks install` adds a PreToolUse hook on shell calls (Claude Code, and Codex, which reports
its shell calls as `Bash` too, with the same output contract: read from codex-cli 0.167.1's own hook schema, not yet
seen in a live Codex session; Codex asks once to trust it). It is silent unless all of these hold: the command looks like a test suite (pytest,
`python -m unittest`, `tests/verify_*.py` and loops over test files, `npm|pnpm|yarn|bun test`, Vitest, Jest,
`go test`, `cargo test`, PHPUnit and `php artisan test`, `make test|check`, tox, plus your own regular expressions
in `offload.patterns`), it is not already going through Orbit (`offload run`, `evidence`, `claim`) or prefixed with
`ORBIT_OFFLOAD=off`, it comes from the main conversation (a subagent's call carries `agent_id`, and the subagent is
the offload), Orbit is on there, offload is not off, and the conversation measured from the transcript at that very
call is past the point. Then it **advises** (a note beside the call: the measured size, the point, the `offload run`
form, and the model for a subagent when one is set for that host) or **blocks** the call with the same reason. The
first check runs before the store or the transcript is opened.

```sh
cosmos-orbit offload                                   # what applies here (mode, point, model) and where each came from
cosmos-orbit offload on|off|advise|block               # this session (on = advise); --global for every session
cosmos-orbit offload --model haiku [--host claude|codex] [--global]   # none: no subagent advice
cosmos-orbit offload --at 150k [--global]              # the conversation size from which the hook speaks
cosmos-orbit offload reset [--session ID | --global]   # back to the next scope
export ORBIT_OFFLOAD=off                               # one terminal; or prefix one command with ORBIT_OFFLOAD=off
```

Precedence, highest first: this session → `ORBIT_OFFLOAD` (mode only) → global → built in (off, 150k, Claude Code:
`haiku`, no built-in model for Codex). Without `--session` or `--global` the change is for this session, found from
`CLAUDE_CODE_SESSION_ID` (Claude Code's shell), `CODEX_THREAD_ID` (Codex's) or the session last seen in this cmux or
tmux pane; with none of them the command asks for `--global`. Session overrides live in the store and are bounded
(the newest 100, none older than 30 days); global values live in `<home>/settings.json`, section `offload`, next to
`handoff`, editable by hand (`patterns` is a list of regular expressions for your own scripts). **To turn it off:**
`cosmos-orbit offload off --global` (or `reset --global`, since off is the built-in mode); `cosmos-orbit hooks
uninstall` removes the hook altogether.

## Large outside outputs kept outside the conversation: lean

Every tool result stays in the conversation and is re-read on every later request. A browser snapshot, a GitHub API
reply or an MCP search result is often 20-200 KB, of which the session needs a few lines. context-mode
(github.com/mksglu/context-mode, Elastic License 2.0: none of its code is used here, only the measured idea) showed
both sides: on outputs of 10 KB and more, the median 99.4% of the bytes never needed to reach the model, while on small
tasks its nine tool schemas cost about 6% more tokens, on some large tasks the model spent extra turns fetching what
had been held back (+29%, +74%), and source reading or debugging gained close to nothing (the model needs the exact
lines there).

So Lean shortens **outside sources only**: MCP tools (except `mcp__brain__` and `mcp__codebase-memory-mcp__`, local
reading), `WebFetch`, and shell commands whose last stage starts with a network command (`curl`, `wget`, `gh` but not
`gh auth|config|...`, `aws`, `gcloud`, `kubectl`, `vercel`, ...: `cd x && curl URL | jq .` is the network, `curl -o f
URL && python3 parse.py f` is not). Read, Grep, Edit and every other shell command are never touched, nor are errors,
images or interrupted output. It adds **no tool** to the session (no schema cost); the way back is a shell command.

From the trigger size (6 KB), the PostToolUse hook keeps the whole output in a local SQLite index
(`<home>/lean/lean.db`, FTS5, the newest 500 outputs, at most 30 days) and the model receives instead, in at most
2,400 characters: the output's shape (JSON keys, the main list and its item keys, or a text's first lines), an index of
the list's short fields (ids, numbers, titles, states), the chunks that match the call and the user's last prompt
(BM25, shown around the matching words), a REF, and the commands to read the rest:

```sh
cosmos-orbit lean show L3f9a2c1                         # the whole output, verbatim (--max to raise the 12k cap)
cosmos-orbit lean show L3f9a2c1 --json 'items[*].title' # values at a JSON path
cosmos-orbit lean show L3f9a2c1 --grep 'timeout|5\d\d' --context 2
cosmos-orbit lean show L3f9a2c1 --lines 120-180 | --chunk 7
cosmos-orbit lean search 'payment step' [--ref L3f9a2c1]
cosmos-orbit lean stats [--days 7]                      # bytes the outputs had, delivered instead, read back
```

**Hosts** (checked against the installed binaries, 2026-12-15). Claude Code 2.1.347 replaces any tool's output from a
PostToolUse hook (`updatedToolOutput`, in the tool's own shape; a mismatched shape keeps the original), so Lean covers
MCP, WebFetch and network shell commands there (live: `claude -p` with an MCP server and with `curl`, 61 KB replies
became 2.5 KB digests that held the answer, and the model answered from them). Codex 0.177.4 takes
`updatedMCPToolOutput` only, and live it made every MCP call from inside an `exec` script (`tool_use_id` `exec-...`),
even with `code_mode = false` in `config.toml`; the script received the original output whatever the hook returned. So
in Codex Lean stays out of those calls and only a direct MCP call would be shortened; Codex already cuts long output
itself (a 61 KB reply reached the model as about 44 KB with a truncation warning). **Code Mode** (Claude Code's REPL,
Codex's exec): a script receives each tool's output and returns what it chooses, so the hook stays out; replacing the
output would break the script. A script that fetched something large pipes it through Lean itself:

```sh
curl -s https://api.example.com/items | cosmos-orbit lean put --label items --for 'payment errors'
cosmos-orbit lean put --file reply.json                 # an output the script already saved
cosmos-orbit lean run --label issues -- gh api repos/o/r/issues --paginate   # run it here; exit code kept
```

`put` and `run` work whatever the mode (they are explicit) and print a small output as it is. When Lean is on, a
session starts with one line saying what changed and the way back (in Code Mode: the `put` form).

**Where it pays, measured on this machine** (`scripts/measure_lean.py`, the last 30 days of Claude Code and Codex
transcripts, read only): about 99% of the work ran in Code Mode, where scripts already return only what they choose.
Of Code Mode's large results, code reading was 78% (Claude) and 64% (Codex), outside data 14.5% and 24%. Piping the
large outside fetches through `lean put` would have cut what was re-read by about 6% (Claude) and 19% (Codex), an upper
bound; in plain sessions, 40 of 60 WebFetch results were large and Lean cuts their bytes by 87%. Run the script to see
your own numbers.

```sh
cosmos-orbit lean                                      # what applies here and where each value came from
cosmos-orbit lean on|off|measure                       # this session; --global for every session
cosmos-orbit lean --at 10k --digest 3000 [--global]    # the trigger size, and what reaches the model instead
cosmos-orbit lean reset [--session ID | --global]      # back to the next scope
export ORBIT_LEAN=on                                   # one terminal (mode only)
```

Precedence, highest first: this session → `ORBIT_LEAN` → global (`<home>/settings.json`, section `lean`: also
`skip`, regular expressions of tools to leave alone, and `patterns`, of shell commands to treat as the network) → built
in (**off**, 6k, 2,400). `measure` changes nothing and records what Lean would have done (`lean stats`). The hook comes
with `cosmos-orbit hooks install` (Claude Code matcher `mcp__.*|WebFetch|Bash`, Codex `mcp__.*`) and returns at once
when Lean is off; `hooks uninstall` removes it. Checked by `tests/verify_lean.py`.

## The machine's room: heavy commands wait their turn

Every limit Orbit had was per session (at most 5 subagents at once, one handoff point each). On 2026-11-30 21:44
(macOS, 24 GB of memory) three tasks under automatic supervision and five subagents, each in its own worktree, ran
`npm run typecheck` and vitest again and again. The kernel's own record (`JetsamEvent-*.ips`) showed 43 node
processes holding 21 GB and one tsc 4.4 GB; it killed 739 processes. The disk was 97 % full, so nothing could be paged
out. Each session kept its own limit; nothing counted the machine.

Before a heavy command (a test suite as offload knows them, a type check, a build: `npm run typecheck|build`, `tsc`,
`next build`, Vite, webpack, Turbo, `xcodebuild`, `swift build|test`, Gradle, `cargo build|check`, `go build`,
`docker build`, `docker compose up`, also through `offload run`), the same PreToolUse hook measures, at that call:

- the memory the system can still give (macOS `kern.memorystatus_level` of `hw.memsize`; Linux `MemAvailable`) and
  the kernel's memory pressure (`kern.memorystatus_vm_pressure_level`);
- the free disk on Orbit's volume;
- the heavy commands running now (one `ps`: each command with its whole process tree, `node …/.bin/tsc` counted
  as tsc) and the places granted in the last 2 minutes: a granted command seen running holds what it has not grown
  into yet, one not seen within 20 seconds holds nothing (it ended);
- what that kind of command took **on this machine**: the largest tree seen, learned at every heavy call and on each
  round, forgotten after 30 days. A kind never measured counts an eighth of the memory.

The rule uses shares of the memory, not numbers about one machine. Under critical kernel pressure the command is refused.
Otherwise one heavy command always starts when no other runs (waiting would wait for nothing). Beside another one it is
refused when the free disk is under half the memory, or when the memory left after the reserved places and a tenth kept
for the system (a fifth while the kernel reports pressure warn; until 2026-12-10 warn meant one at a time, which on a
48 GB Mac with 20 GB free refused 309 of 663 heavy commands in two days) is less than what that kind took here. Parallel hooks decide one at a time (`BEGIN IMMEDIATE`), so six
subagents asking at once get the places there are, not six. A refusal names what runs and asks the session to wait or do
other work; the way round is for the user to choose. Where nothing can be measured nothing is refused.

The same measure holds back the wake-ups: while the kernel reports pressure or the disk is under half the memory, the
supervisor and the round type nothing into an idle session (`machine_busy`) and look again later.

**Who holds the memory.** The gate looks when a heavy command starts; what is already there it cannot refuse. On
2026-12-22 the same Mac stopped answering again: the gate had refused three commands in its last seven minutes, but a
container VM, the browsers and every session's MCP servers were counted by nobody, nobody was told, and no record was left.
So each round of the dashboard now adds up every process under its holder (the coding session it descends from, the
automated browser, Docker, its application) and keeps the largest for a week: every round under pressure, every 5 minutes
otherwise. When the kernel reports critical pressure, or warn with less than a fifth of the memory left, you are told once
who holds it. `machine free` lists what can be stopped, with its size and why, and stops only the IDs you name; Orbit never
stops anything by itself. Sizes are what the kernel charges a process, compressed pages included: the resident size `ps`
reports reads low exactly when memory is short (a model service of 1.9 GB showed 58 MB).

```sh
cosmos-orbit machine free       # who holds the memory, and what can be stopped to give some back
cosmos-orbit machine free ID …  # stop the ones named
cosmos-orbit machine            # memory, pressure and disk now, what runs, the sizes learned, recent grants and refusals
cosmos-orbit machine off|on     # the switch (built in: on), <home>/settings.json section "machine"
ORBIT_MACHINE=off npm run build # one command anyway
```

## When a session hits its usage limit: routes

A session that hits its usage limit can do nothing until the reset. Claude Code writes a line for it into its
transcript (`error: rate_limit`, status 429, "You've hit your 5-hour limit · resets 2:50pm (Asia/Seoul)", the reset
time in `quotaLimits.resetsAt`); Codex reports `rate_limit_reached_type` in its token counts. Orbit reads that, and the
next prompt you type there is not sent — it would only fail — but answered with the routes usable right now:

```
Orbit: Claude Code on your Anthropic account stopped at its 5-hour limit · resets 22:47 (in 1h 29m).
Switch in this pane — type a number or a name as your next prompt; the request you just typed is carried over:
  1  codex      Codex on your OpenAI account
  2  kimi       Kimi K3.1 Pro on Ollama cloud · until 2026-12-16 (29 days left)
  (or quit and run: cosmos-orbit route run NAME --carry)
  -  trial      ended 2026-11-16
Or wait until 22:47 and type again. Not limited any more (another account, a new plan)? Send the same words again
and they go to this session. Add a route: cosmos-orbit route add NAME …
```

Type `2` and Orbit quits the session (`/exit`), waits until it is gone, and starts the route in the same pane (cmux or
tmux; elsewhere it shows the two commands to run). In cmux, Claude Code puts the blocked pick back into its input and
cmux protects that draft; Orbit sends each clearing key unforced first and forces only the ones cmux refuses over that
just-blocked pick, so the protection stays on for everything typed after it (the automatic handoff's `/clear` clears
the request it blocked the same way, however many lines it has). The new session
takes the task over and runs the request you typed before the switch, as after a handoff. Orbit never switches by itself, and
a limit with no known reset (out of credits) is shown once, then you may simply try again. Orbit blocks on what it
read, and that may not hold any more (a new plan, credits bought): the same words sent again — in Claude Code, Enter
on the words it puts back — go to the session, which answers or refuses again, and a refusal is a new limit line that
brings the offer back. When the route you left
resets, the session on the other route mentions it once, and typing that route's name switches back. A round never types
a continuation into a session stopped at its limit, and Claude Code's `StopFailure` hook announces the limit in the
task's panes when it happens (run `cosmos-orbit hooks install` again after updating, to add that hook).

A route is `claude` or `codex` on the account your shell already has, or one you add: Claude Code against an
Anthropic-compatible endpoint, for example a model on Ollama's cloud.

```
cosmos-orbit route add kimi --base-url https://ollama.com --model kimi-k3.1-pro \
    --key keychain:cosmos-orbit-ollama --until 2026-12-16 --label 'Kimi K3.1 Pro on Ollama cloud'
security add-generic-password -a "$USER" -s cosmos-orbit-ollama -w     # macOS asks for the key; or --key env:OLLAMA_API_KEY
cosmos-orbit route list
```

The key is read from the environment or the keychain only when the route starts, and passed to the host in its
environment (`ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, the route's model for every model Claude Code asks for): it
is never stored, typed into a pane or printed. `--until` is the last day a route is offered (a free period, say); after
it the offer lists it as ended and `route run` refuses it without `--force`. On an added route Claude Code's claude.ai
connectors are off (another sign-in takes precedence); local MCP servers and Orbit's hooks run as usual.
`tests/verify_routes.py` checks it end to end with the real `claude` against a local stand-in endpoint.

**You can ask for the offer at any time, not only at a limit.** A short prompt that asks to change the model or to run
on a route or model by name — `kimi로 바꿔줘`, `올라마 모델 쓰고 싶어`, `다른 모델로`, `switch to codex`, `use glm-5` —
is answered by the same numbered list instead of a turn. Type a number or a name (in Claude Code, after the words it
puts back in the input is fine) and the pane switches; send the same words again, or anything else, and they go to the
session as usual. A request for work that mentions a model ("Organization 모델 변경", "모델 전환 기능 개발") or several
lines is never taken for one.

**A switch is one pick, and it says so when it did not happen.** `claude` and `codex` are offered first, the routes
you added after them. The session a switch starts runs in the permission mode of the one you left: Claude Code's mode
as its hook reports it, Codex's approval policy and sandbox as its rollout records them. On the same host the mode is
kept as it was; across hosts only the one mode both have is carried — nothing asked and no sandbox (`claude
--dangerously-skip-permissions` ↔ `codex -a never -s danger-full-access`) — and any other mode starts the other host in
its own default, never with more than you gave. Options you pass after `--` are used instead, and `cosmos-orbit route
mode off` starts every route in its host's default (`route list` shows which). When the typing fails (cmux refused a
key because you went on typing, say), the next prompt in that session is answered with the terminal's own words and
the command to run by hand, and the same number or name tries again; while the keys are still being typed, a second
pick starts nothing. A pick, a route's name typed alone, or the words that asked for the switch never reach the model
and are never recorded as a change of what the task must deliver. `route run` starts a session only in a terminal:
from a shell nobody watches it is refused (`-- -p PROMPT` and `-- exec PROMPT` answer once and need none).

**Every switch carries the conversation.** Orbit keeps where the session was — its last turns in its own words, the
files it changed, the request held at a limit, the task — and hands it to the new session when it starts, once, in the
same form whichever host each runs on (Claude Code → Codex, Codex → Claude Code) and whether or not an Orbit task is
attached; a task is also taken over as after a handoff. A later switch inherits the capsule actually served to the
session it leaves as well as that session's new turns, so Claude → Kimi → Claude → Codex → Kimi can keep the same
context and task. Nothing is summarised by a model on the way.

**A route's end need not be known.** When a route's service refuses for payment — its free period over, its credits
spent, a plan it needs (HTTP 402, or its own words: Ollama answers "this model requires a subscription") — the
session's next prompt gets the offer with the request carried, as at a limit, and the route is listed as refused and
not offered again until `cosmos-orbit route on NAME` says it answers again (adding it again clears it too): waiting
does not bring it back. Claude Code and Codex both: Claude Code records such a 403 as `authentication_failed`, Codex
ends the turn on it. A 401 for a wrong key or a network error is not taken for one. `--until` stays for an end you do
know.

**Code Mode on or off, in words, with the conversation.** Claude Code decides Code Mode once, when a session starts,
and keeps Claude in Chrome and computer use out of it, so a check in the browser needs a session started without it;
and a session started in Code Mode resumes only with Code Mode on. Say `코드모드 꺼줘` (or `코드모드 켜줘`, `turn off
code mode`) and no turn runs: like a route switch, the session quits in its pane and Claude Code starts there again
with Code Mode the other way (off adds `--chrome`), carrying the conversation, the task, the permission mode and a
request asked with it (`코드모드 끄고 로그인 화면을 브라우저로 확인해줘`). `cosmos-orbit route run claude --code-mode
off|on` does the same by hand. A question about it (`코드모드 끌 수 있어?`) or work on such a feature goes to the session;
already that way, a Codex session, or turning it on for a route on another service is answered in one line.

## Several Claude accounts, switched without a proxy

A proxy in front of Claude Code (`env.ANTHROPIC_BASE_URL` in `~/.claude/settings.json`) can move requests between
accounts, but every open session reads that setting and Claude Code refuses Code Mode "through a gateway or proxy":
on 2026-11-30 a Code Mode session, whose only tool is the script runner, had 11 calls in a row refused. Orbit switches
accounts by changing Claude Code's own sign-in instead (the keychain item `Claude Code-credentials` and the profile in
`~/.claude.json`). Requests still go straight to Anthropic, Code Mode stays, and every open session, its subagents and
teammates use the new account within 30 seconds (Claude Code reads the sign-in again once its cache is that old).

```
cosmos-orbit account add [--email A]     # Claude Code's own browser sign-in, in a private folder
cosmos-orbit account import              # the account Claude Code is signed in to now (--teamclaude: a proxy's)
cosmos-orbit account                     # every account, like a proxy's status
cosmos-orbit account switch 2 · status 2 · on|off 2 · priority 2 5 · remove 2 · auto on|off · threshold 98
```

```
> 1 you@example.com  Your Org · team · max 5x · priority 100  [in use]
    5-hour    [██████░░░░░░░░░░░░]  31%  resets in 3h05m (14:30)
    Weekly    [██████████░░░░░░░░]  53%  resets in 4d7h (12-04 19:00)
    Fable wk  [█████░░░░░░░░░░░░░]  29%  resets in 4d7h (12-04 19:00)
    Login     access token valid 6h06m (Claude Code renews it) · refresh token expires in 28d18h (2026-12-29)
```

Sign-ins live in your keychain (`cosmos-orbit-account-<accountUuid>`), never in a file; `accounts.json` keeps who each
account is, its priority, on or off, and the usage last read (Anthropic's `/api/oauth/usage`, what `/usage` shows).
Before switching away, Orbit copies Claude Code's current item back into that account's slot, so the tokens Claude Code
renewed are never lost; it renews only accounts Claude Code is not using. With `auto on` (the default) the round reads
the account in use every few minutes and switches when it reaches the threshold (98%) of its 5-hour or weekly window,
or at once when a session stops at its limit: to the account with room, lower priority first, then the weekly window
that resets soonest. Not on a per-minute rate limit, and not twice within two minutes. The session that stopped is sent
back by the round 35 seconds after the switch (not after the usual five-minute wait); each session open across a switch
hears it once at its next prompt, with its stopped subagents listed by the agent id that resumes them.

A session whose every tool the host refuses (Code Mode withdrawn, say) is no longer sent back to work: the Stop tells
you once, with the way out (`코드모드 꺼줘` here, or `cosmos-orbit route run claude --carry`), and the round leaves it.

## Messages between sessions: an idle session wakes up by itself

Sessions can talk to each other: Codex to Claude Code, Claude Code to Claude Code, through a mailbox
that each host reads in its hooks. **A hook runs only when something happens in that session**: you
submit a prompt, a tool call ends, a turn ends. **A session waiting at its input line runs no hook, so a
message sat unread until you typed "check it" into that session yourself**, which made you the
messenger.

**Orbit closes that gap.** Every Orbit hook records the terminal its session runs in (a cmux surface or
a tmux pane). The sender calls one command right after it delivers a message:

```sh
cosmos-orbit wake --session RECEIVER_SESSION_ID --from codex     # or --surface PANE; both repeatable
cosmos-orbit wake --session RECEIVER_SESSION_ID --check          # only report what that screen shows
```

A detached waker then looks at the receiver's screen and acts on what it sees:

| The receiving screen | What Orbit does |
|---|---|
| working (`esc to interrupt`) | `--when-busy wait` (default): waits until the turn ends, then wakes it · `--when-busy skip`: nothing, because the mailbox delivers at the next tool call or turn end |
| the input line is empty | **types one fixed line and Enter**; the receiving prompt hook delivers the message with it |
| **you are typing there** | **never erases anything**: one notification, then it waits until the input is empty |
| not an input box (a dialog, a shell) | types nothing; notifies and keeps looking |
| not in cmux or tmux | notifies only (nothing can type there) |

The line is fixed ASCII: `Orbit: a message from another session arrived. Read it and fold it into the
task; reply only if a reply is needed.` **Orbit's prompt hook recognises it: it is never recorded as
your prompt, never changes the goal, never triggers a handoff, and the session is told that the message
is another agent's words, not your instruction.**

Bounds, so two agents cannot keep each other busy: one waker per pane (it delivers every message
waiting there), at least 20 seconds between two typed wakes in one pane, at most 20 per pane per hour,
and a waker gives up after 30 minutes (the message stays in the mailbox). A pane that a newer session
took over is not woken for the old one. **Typing follows the same switch as the automatic handoff**:
`cosmos-orbit context auto` types, `cosmos-orbit context tell` only notifies.

How the screen is read (measured on Claude Code 2.1 and Codex, plain text without colours): working
shows `esc to interrupt`; Claude Code's input is the `❯` line between two rules, empty when nothing
follows it or only its `Try "…"` placeholder; Codex's input is the `›` line, empty when it shows one of
the placeholders found in its binary. **Anything else counts as your text: the safe direction.**

Verified: `tests/verify_wake.py` (screens measured from real sessions; every rule has a control, and
eight deliberate breakages each turn it red; real typing into a throwaway tmux session), and a live run
in cmux with Claude Code: with text left in the input, nothing was touched for 7 seconds and one
notification appeared; once the input was emptied, the line was typed, submitted and answered.

Connecting a mailbox is one call in its send command, for example:

```python
import shutil, subprocess
orbit = shutil.which('cosmos-orbit')
if orbit:   # best effort: a send never fails because of it
    subprocess.run([orbit, 'wake', '--from', sender, '--when-busy', 'skip' if delivers_mid_turn else 'wait',
                    '--session', receiver_session_id], capture_output=True, timeout=20)
```

Where it keeps its records, under the Orbit home: the `terminals` table (session → pane), `wake/log.jsonl`
(each waker run and its outcome), and a `message_wake` event in the receiving session's task.

## Voice: events said aloud, sessions switched by name

Nothing to turn on in Orbit: while Claude Code's `/voice` is on, Orbit says what happens, one line at a time; with
`/voice` off, or never turned on, it says nothing. `/voice` is read when each event happens, as Claude Code reads it
(the user's settings, a project's `.claude/settings.local.json` or `.claude/settings.json` over them, a managed
policy's off over everything), so turning it on or off is heard from the next event in every session. When a turn
ends, the session in the pane the keyboard is in says it is done and its conclusion ("끝났어요. …"), or, when the
answer ends with a question to you, the question ("답을 기다려요. 어느 쪽으로 할까요?"); code, tables, links and paths
are never read. Every other session says one line, with the name to say to go there: "루미 위젯 세션이 끝났어요",
"루미 위젯 세션이 답을 기다려요. …", "Aeris 통합의 AEO 프롬프트 최적화 세션이 …" when its workspace has several panes,
"옆 칸의 … 세션이 …" for the other pane of the workspace you are in. A session stopped by an error says so wherever you
are looking ("루미 위젯 세션이 오류로 멈췄어요"). One voice at a time; new input in a session stops what it was reading;
`cosmos-orbit voice stop` stops everything. Korean uses a Korean voice (Yuna first). A `claude -p` or `codex exec`
run says nothing, and nothing is said from a turn Orbit sends back.

Hearing and speaking are separate. The switch decides only what you hear, and it is read at each event; what you say
is written by Claude Code's `/voice` under its own setting, which Orbit changes only when you ask. With nothing set the switch is
`auto`: events are heard while `/voice` is on. `cosmos-orbit voice off --global` keeps Orbit quiet while `/voice` is
on (`ORBIT_VOICE=off` for one terminal), `voice on --global` speaks without `/voice` (Codex alone), `voice auto
--global` follows `/voice` again (`voice reset` removes a scope's own setting), and `voice status` shows the setting
and what decides now (`setting`, `mode`, `mode_source`). A prompt that only says so, typed or dictated, sets it for
every session and is answered aloud instead of reaching the model: "올빗 음성 꺼 줘", "올빗 음성 켜", "음성 자동으로";
"음성 파일 꺼내 줘", or a longer request that mentions it, goes on to the model.

Claude Code's own `/voice` can be changed the same way: "보이스 탭으로" (tap space to start, tap again to stop and send),
"보이스 홀드로" (hold space while you speak), "클로드 보이스 꺼" / "클로드 보이스 켜" ("voice tap", "voice hold", "claude voice
off" in English), or `cosmos-orbit voice claude tap|hold|off|on` (no argument: how it is set now). Orbit writes what
`/voice tap|hold|off` writes to your user settings (`voice.mode`, `voice.enabled`, `voiceEnabled`), every other key
kept, in one atomic replace; every running Claude Code reloads the file and takes it at the next key press (measured
on Claude Code 2.1.335: the change is picked up in about 2 seconds). When a project's or a managed policy's voice
setting overrides yours, Orbit says so. "보이스 꺼" alone stays Orbit's own switch, and "보이스 탭 컴포넌트 만들어 줘" goes on
to the model.

Orbit reads with macOS `say` (espeak-ng or espeak elsewhere) until you install another engine; nothing more comes with
the install. `cosmos-orbit voice engines` lists them (kind, installed, size, whether it sends anything out); `voice
install NAME` builds an environment of its own under `<home>/voice/engines/NAME` (never Orbit's or the system's),
fetches the model, checks it with one Korean line and selects it; `voice use NAME` picks another (`voice use say` goes
back) and `voice remove NAME` deletes one. Listed: `supertonic` (Supertonic 3, an on-device voice that reads Korean),
`whisper` (listening: Whisper large-v3-turbo through mlx-whisper, Apple Silicon) and `edge` (Microsoft's voices: each
line is sent to Microsoft, so it is installed and selected only with `--allow-remote`). Another model or service is one
entry under `settings.json` → `voice` → `engines`: its kind, what it installs, its model and the command that speaks
or writes. A chosen engine that is missing or fails is read by `say`, never silence. The measurements behind the list
are in `harness/voice_engines.py`; checked by `tests/verify_voice_engines.py` (fake engines, player and say through the
real hooks; `ORBIT_VOICE_REAL_HOME` adds the real supertonic → whisper round trip).

Only `voice install` goes online. An installed engine runs offline (`HF_HUB_OFFLINE=1`; measured 2026-12-07,
mlx-whisper otherwise asked huggingface.co for its files on every transcription, and with its model folder emptied
started fetching the 1.6 GB again in the middle of a listening): a model gone from the disk fails in about a second,
the reader falls back to `say`, and the listener says "받아쓰기 모델이 이 맥에 없어요 … 인스톨 위스퍼를 다시 실행해 주세요".
Off is off at once: `voice off` stops the line being read; `voice hotkey off` also ends a listening or a conversation
the shortcut started (cancelled, nothing sent, the microphone closed); `voice remove NAME` deletes everything the
engine wrote (its Hugging Face files stay in its folder) and, for the listening engine in use, turns this home's
shortcut off so its keys go back to other apps. Unused costs nothing: the installer sets up no engine, no shortcut and
no microphone; the shortcut, once on, waits with about 17 MB and no CPU (measured: 0.34 s of CPU in three days).

A short prompt that only asks to move, typed or dictated (Claude Code's `/voice`, the Mac's dictation), moves the
screen and the keyboard in cmux instead of reaching the model: "루미 위젯으로 옮겨 줘" (a workspace by its sidebar
name), "3번으로 가" (its place from the top), "AEO 프롬프트 최적화로 옮겨" (a pane by its tab title), "옆 칸으로",
"다음으로" / "이전으로", "switch to …". Orbit selects the workspace (`cmux select-workspace`), focuses the pane
(`cmux focus-panel`) and says where it went, so the next words go to that session. A name that matches nothing goes
on to the model unchanged ("이 함수를 utils로 옮겨 줘"); several places alike are named back and nothing moves.
`cosmos-orbit go NAME` does the same from a shell or a Shortcut; `cosmos-orbit go` lists what can be named.

With Bluetooth earphones: what a dictation writes is read as typed ("음, 루미 위젯으로 가 줘.", "삼 번으로", "세 번째로",
"네, 맞아요."). A reading heard on an earphone starts with a moment of silence, so the first words are not lost while
it wakes. Taking the earphone out (the sound would move to the speakers) stops the reading, and an answer queued for
it is not read out to the room. Opening a microphone, to give the next command, stops the reading, and the next one
waits until the microphone closes. `cosmos-orbit voice status` shows where answers are heard now (`heard_on`). The
devices are read from Core Audio (macOS; nothing to install). Checked by `tests/verify_voice.py` (a fake cmux, a
fake speech engine and a fake earphone and microphone, with controls, then the real Core Audio and say).

A voice conversation has no end: in Codex's `/voice` or the ChatGPT / Codex desktop app's conversation mode a turn ends
at every pause and the conversation's own voice says each answer. So a Codex turn that ends inside an open conversation
says nothing, and any other reading (a Claude Code session finishing meanwhile) waits while one goes on and is read
once it ends, however long it runs. Orbit reads this from what Codex writes into its transcripts
under `~/.codex/sessions` (`realtime_session_started` … `realtime_session_closed`; one not written to for ten minutes
is taken as over); checked by `tests/verify_voice_conversation.py`.

### Orbit's own listening: a shortcut, then a move or a message

`cosmos-orbit listen` listens once, only when called: it records from the default microphone (ffmpeg), writes it down
on this Mac with the STT engine you installed (`cosmos-orbit voice install whisper`; nothing is sent out) and then:

- a move ("루미 위젯으로", "옆 칸으로", "3번으로") moves there, as when typed;
- Orbit's own switches ("올빗 음성 꺼", "보이스 탭으로", "코덱스 멈춰", "올빗 듣기 홀드로") are done;
- other dictation goes to the last selected Claude Code or Codex session. The shortcut service remembers cmux focus
  changes and keeps that session selected when you visit a shell. Each utterance keeps its target while Whisper runs.
  If cmux reports an existing draft or dialog, Orbit sends the words to that session’s cmux agent inbox. If the
  target is gone or delivery fails, Orbit keeps the words on the clipboard and tells you.

What was done is said in a few words, unless Orbit's voice is off. A short sound marks the microphone opening and
closing. Nothing heard is not written down at all (Whisper writes "시청해 주셔서 감사합니다" for a quiet room).

```bash
cosmos-orbit voice hotkey on                 # a login item: option+space anywhere calls it (--key option+cmd+f19, …)
cosmos-orbit voice listen auto               # built in: the press chooses (below)
cosmos-orbit voice listen hold               # hold: heard while the keys are held (a short tap listens on as listen)
cosmos-orbit voice listen listen             # listen: one press, heard until the words end; press again to stop
cosmos-orbit voice listen continuous         # follow the selected agent between utterances; press again to end
cosmos-orbit voice listen walkie             # strict push-to-talk: every release ends recording
cosmos-orbit voice listen pinned             # keep the starting agent for the whole conversation; press again to end
cosmos-orbit voice hotkey status | off
```

In continuous or pinned mode, press and release once to start. Say “이 세션에 고정해 줘” to pin the
selected session, “선택한 세션 따라가” to follow focus again, or “그만 들어” to stop. Mode changes take effect
during the conversation and persist for the next shortcut press. Say “올빗 말로 전송” to collect phrases in each session until “올빗 전송” (or “전송” on its own). “올빗 취소” clears that session’s draft. Stopping keeps unsent text on the clipboard. “올빗 자동 전송” restores sending after pauses. Say “워키토키 모드로” for push-to-talk or “연속 모드로” for continuous listening.

Two keys, option+space (ctrl+space is macOS's input source switch, cmd+space is Spotlight). Built in, the press
chooses how to listen, so nothing has to be set first:

| Press | What it does |
|---|---|
| a short tap | listens once: the words, then a quiet moment, and they are sent |
| held | listens while held; letting go sends the words |
| two taps | the conversation: each stretch of words is sent, until one more press or "그만 들어" |
| a press while it listens | ends it now (the words said so far are sent) |

A tap is timed on the keys (shorter than 0.4 s), not by the sound recorded, and every press starts listening at once,
so no word is lost while it is decided; the second tap of a double tap (within 0.5 s) cancels the first one's
listening, with nothing written down or sent. The way it listens is also said, to any session: "올빗 듣기 자동으로",
"올빗 듣기 홀드로", "듣기 방식 리슨으로". It goes no further than Orbit and applies from the next press. Keys another app
already holds are not taken: `voice hotkey status` says so, and Orbit says it aloud, since a login item started at
login has no terminal. The shortcut is registered with macOS's own hot keys: no Accessibility or Input Monitoring
permission, nothing else typed is seen.
Checked by `tests/verify_listen.py` (fake sound levels, engine and cmux; `ORBIT_LISTEN_REAL=1` presses a real shortcut
through System Events and sees the listening it starts).

## Unattended in a private clone

```sh
cosmos-orbit doctor
cosmos-orbit start --provider codex --workspace /path/to/repo \
  --check '["python3", "verify.py"]' 'Your complete request'
```

`--workspace` must be a clean, committed Git repository root. Orbit makes a private clone without
an origin remote. The source checkout, uncommitted and ignored files are not copied or changed;
submodules are currently unsupported. Review and transfer the resulting patch yourself.

Use `--provider claude` for Claude alone. Executor calls keep the engine's native settings,
project guidance, skills and memory behaviour. Native permissions remain in force. The shell
runs inside the native CLI sandbox; Claude requires its sandbox and cannot retry unsandboxed.
`--public-web` explicitly permits public research; it does not authorise account writes or orders.
Custom MCP servers and hooks remain user-controlled and are outside the shell sandbox boundary.
Project settings that are uncommitted or ignored are absent from the clone; native memory keyed
to a checkout path can differ from a direct terminal session.

`--check` is optional and repeatable. Each value is a JSON argument array owned by the user;
the model cannot replace it. These trusted commands run locally with the user's permissions,
without an implicit shell. They must be safe to repeat after an interrupted check.
Without fixed commands, Orbit still records the workspace fingerprint and independently reviews
the completion claim; it does not pretend that a test suite was configured.

## The loop

1. Keep the **original request and every correction**. The mandatory G0 criterion checks the whole
   request even when an executor's proposed checklist misses something.
2. Freeze explicit `--done` items (about twelve reads well; more are accepted), or obtain them from the executor (its first response
   unattended, `cosmos-orbit done` attached). There is no separate planner call. A later
   `feedback --done` explicitly replaces the checklist.
3. Resume the owned native session while work remains (unattended), or hand the brief back to the
   user's session (attached). A failed fixed check returns its real failure output directly to the
   executor, without paying for a reviewer first.
4. When the executor claims completion and current fixed checks pass, use a fresh context to
   inspect the actual workspace and run independent, read-only counterexamples. Missing work
   returns to the executor. Scope drift or an essential question is shown to the user.

The reviewer must produce evidence for every completion ID. Empty evidence cannot pass. A
successful native tool observation is required for `verified`; a claim that tests were run is
insufficient. Evidence the executor recorded about itself is handed to the reviewer as claims to
check, never as proof. Read-only review cannot change the fixed commands or implementation, and
any workspace change during review invalidates the evidence. Review is proportional to the stated
task, rather than an invitation to keep expanding it. These checks reduce unsupported completion
claims; they are not mathematical proof of arbitrary software correctness.

```sh
cosmos-orbit start --provider claude --workspace /path/to/repo \
  --done 'The requested behaviour works for the stated inputs' \
  --max-turns 8 --queue 'Your request'
cosmos-orbit worker --background
cosmos-orbit feedback TASK_ID 'Keep the original purpose; also handle this case.'
cosmos-orbit verify TASK_ID
```

`verify` rechecks a saved result without rerunning implementation. Failed checks or unmet
requirements remain visible for feedback. Execution stops as `verified`, `needs_input`,
`stalled`, `interrupted` or `paused`; active phases are `received`, `working`, `checking`,
and `verifying`. An attached task stays `working` while your session works and carries its
stop reason (`checks_failed`, `unmet`, `detached`) in the brief. The executor-turn limit for
unattended work defaults to eight and is explicit, not a clock deadline. Repeated unchanged files,
remaining work and observed tool evidence can report `stalled`. A supported negative research
result can be a valid conclusion.

## Recovery and continuity

Orbit saves a durable native-call receipt **before launch**: its owned session, private output
paths and process identity. A small supervisor retains the task/workspace locks and saves the
exit receipt even if the foreground app dies. Native tools do not need to preserve those locks.

When the worker or app starts again:

- A still-live owned process is allowed to finish. Recovery never starts a competing executor.
- A terminal response already saved by the CLI is recovered before requesting any new work.
- An incomplete response resumes the owned session with the original goal, corrections and
  retained files. The executor is told to inspect them and continue only missing work.
- Interrupted completion review reruns current fixed checks and recovers or repeats the independent
  review. It does not rerun implementation merely because the reviewer was interrupted.
- Explicit provider usage limits and temporary connection failures record a retry time. The worker
  waits and resumes when it is due, with at most five consecutive automatic failure retries.
  An explicit reset time in supported CLI messages is honoured. Silence is never a retry signal.
- An attached task needs no process at all between turns: the ledger is the state, and the next
  session start re-presents it.

Opening the interactive `cosmos-orbit` app starts the local worker for previously authorised work.
`worker --background` keeps it running after the terminal closes. A foreground task deferred by a
provider limit also starts a background worker so the retry does not require another instruction.
No operating-system login service is installed. Reopening the app after a computer restart starts
recovery. Native sessions, filesystem and provider availability still determine what can be recovered;
arbitrarily detached jobs and external side effects are not an exactly-once execution guarantee.

```sh
cosmos-orbit pause TASK_ID
cosmos-orbit resume TASK_ID
cosmos-orbit handoff TASK_ID [--write PATH]
cosmos-orbit switch TASK_ID --provider claude
```

A user pause or Ctrl-C is preserved. Automatic recovery never clears it. Engine/model switching
applies at a safe boundary and retains the original request. Context measurements, the handoff
point, checkpoints and session rotations stay visible; a manual handoff retains the goal,
checklist, corrections and evidence. Native CLI compaction continues normally. Automatic handoff
rebuilds a fresh session from the ledger; it never calls a model to write the handoff.

## Start again at login

```sh
cosmos-orbit service install [--port 55050] [--lang ko]    # or: ./install.sh --service
cosmos-orbit service status
cosmos-orbit service uninstall
```

After a restart Orbit comes back without anyone typing a command. Two definitions are registered with the
platform's own service manager (macOS launchd LaunchAgents in `~/Library/LaunchAgents`, Linux systemd user units in
`~/.config/systemd/user`):

- **dashboard** — `cosmos-orbit dashboard --no-open` on a fixed port (default 55050), started at login and again
  whenever it exits. Observation never starts model work. It also runs Orbit's round once a minute: questions
  waiting for you are told, idle sessions with work left are sent back (see the manager, item 7), and sessions with
  no prompt for days are closed ([After days without a prompt](#after-days-without-a-prompt-the-session-closes)).
- **recovery pass** — `cosmos-orbit worker --idle-exit 120 --when-calm`, once at login. It first waits until the
  machine has settled: 3 minutes after boot and a 1-minute load below one per core, looked at every 15 s. After 20
  minutes it starts anyway, a load that cannot be read does not hold it, and a worker that started meanwhile is left
  to run (2026-11-23, after a forced restart, it started beside nine agent sessions the terminal app reopened at the
  same moment, at a 5-minute load of 78 on 12 cores). Then it continues only work that was already
  authorised before the shutdown (a review a completion claim requested, a call the shutdown interrupted, an
  unattended task that was running) and exits when quiet. It is not a resident worker: hooks, the dashboard and
  `start`/`resume` already start one when work appears, and a resident worker would re-read every task every
  three seconds to wait for it.

Installing never runs the recovery pass, so installing or updating starts no model work; the dashboard starts at
once. Both definitions keep the store (`--home`), and the `PATH` of the shell that installed them, because a service
manager starts programs with a bare `PATH` where the provider CLIs are not found. Without `--port`/`--lang`, a
reinstall keeps the registered values, and running `install.sh` again rewrites a registration made by an earlier
version, so it gains `--when-calm`. A port already held by a dashboard started by hand is refused rather than
fought over. Elsewhere (no launchd and no `systemctl --user`) the command prints the two commands to start at login
with the system's own tool. Logs: `<home>/service-dashboard.log`, `<home>/service-recover.log`.

## Observe the same work

```sh
cosmos-orbit dashboard
cosmos-orbit watch --once
cosmos-orbit status TASK_ID
cosmos-orbit events TASK_ID
cosmos-orbit result TASK_ID
cosmos-orbit lessons
cosmos-orbit evolve
```

The terminal and engine-room view use the same task store, completion checklist, executor
evidence, call history, fixed-check exit codes and stop/retry reason, for both entrances. **Both also
show continuity at a glance: the handoff mode (who types `/clear`), how many panes a message can wake
and the last wake's outcome, and the self-evolution mode with its due candidates.** A task's detail
says when Orbit is typing the handoff or when that failed and you need to type `/clear` yourself, and
its history lists automatic handoffs and message wakes. Effects
represent observed execution and transport; unknown context and remote progress remain unknown.
The six-language view respects reduced motion. Use the same `--home PATH` (or `HARNESS_HOME`) for
hooks, worker and observers. Observation does not start model work.

The dashboard binds to `127.0.0.1` and validates its host, origin and per-launch token. It is a local
single-user interface, not a public server. Do not expose it through a proxy.

## Memory with Cosmos Brain, and imported work

Orbit's ledger answers "what happened in this task"; [Cosmos Brain](https://github.com/honeyground-org/local-brain)
answers "what is still true across all of them". Together they split the work cleanly: Brain hands
the executor the decisions and lessons that matter when a task starts, and only results Orbit has
verified flow back into Brain as memory. An unverified completion claim never becomes a memory.
Orbit works without Brain; Brain works without Orbit.

`--memory off` disables Orbit's memory bridge; it does not disable native CLI memory/settings.
`native`, `brain` and `both` provide bounded, attributed context. `--remember` with Brain queues
historical checkpoints, with idempotency and conflict handling. Memory delivery never changes a
failed task into a completed task, and an acknowledgement is not proof of completed embedding.

```sh
cosmos-orbit config --brain-command '["/path/to/brain-mcp"]'
cosmos-orbit start --provider codex --workspace /path/to/repo \
  --memory both --remember --project-id my-project 'Your request'
cosmos-orbit memory TASK_ID
cosmos-orbit start --workspace /path/to/repo --provider codex \
  --handoff-file /path/to/HANDOFF.md 'Continue the remaining work.'
```

Imported handoffs are historical context, not fresh authority. The original text, source and hash
are retained. Current files and the current request take precedence. This starts a managed task;
it does not attach to an unrelated CLI session or scan other conversations.

## Existing records and installation

Old task/event/message history stays readable. An old native-development task is upgraded only
when execution is requested; old conclusions are not relabelled as new verified evidence. Historical
artifact proposals and pending file batches are retained for inspection rather than replayed with
broader native permissions. `recover --keep-current-files` can abandon a historical pending proposal
without overwriting files. The planner, per-turn manager and artifact execution loops are removed.

`cosmos-orbit` is the main command and `harness` remains an alias. Existing `HARNESS_HOME`,
`HARNESS_INSTALL_DIR`, `HARNESS_BIN_DIR` and private storage paths remain supported. Run `install.sh`
again to update, or use `pipx install git+https://github.com/honeyground-org/cosmos-orbit.git`.
The installer starts no service by itself unless asked: `--launch` opens the app and `--service` registers the
login service ([Start again at login](#start-again-at-login)); once registered, running `install.sh` again keeps it on
the new code. Uninstalling the application
retains private task data. No host auth files, global CLI settings or shell profiles are rewritten
except by the explicit `hooks install` / `hooks uninstall` commands, which edit only the `hooks`
entries that carry the `cosmos-orbit hook` marker and keep a backup.

Private SQLite state, native transcripts, call receipts, patches and worker logs must not be published.
Interrupted calls may lack usage; unknown duration and usage are not fabricated. The repository
has no runtime Python dependencies. Model-free checks live in `tests/` (`python3 tests/verify_attach.py`).
See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

The public interactive demo is generated from the installed UI using synthetic fixtures only:

```sh
python3 scripts/build_demo.py
python3 scripts/build_demo.py --check
```

It makes no provider calls or runtime requests and is not evidence of real task completion or
recovery. Process-fault probes and live-provider validation are separate. Full power-loss/network
recovery and general long-task productivity require further real-world evidence.


### When a completion claim becomes stale

A completion claim is a proposal for verification, not proof that the user's goal is finished.
If requirements change or completion goals are revised while verification is queued, Orbit clears the
old claim, records the remaining work, and resumes the attached executor when its input is idle.
This recovery does not wait for another task to release the shared workspace. A review already
holding the task lease remains protected; queued user changes are reconciled when it releases it.

The brief and observer distinguish executing checks, an executing review, a workspace wait, a queued
review, and a stopped worker. They no longer say that checks passed or a reviewer is running merely
because a verification flag is set. Supervision restarts a missing worker for an already authorised
pending verification. Questions about the next work or remaining steps do not add new requirements.

A successful native Claude Code `/login` makes earlier account-limit observations stale. Orbit lets the next request retry and accepts a fresh refusal if the new authentication is also limited. It clears the stale account offer without changing the task or starting another model; named or numbered route choices still run before an active-limit gate. Login success does not clear an added endpoint's independent API-key refusal.
