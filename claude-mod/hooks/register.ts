import type { EngineInterface, Register } from 'claude-code'

// Cosmos Orbit's automatic handoff in the background.
//
// Without this mod, Orbit hands a full session to a fresh one by typing `/clear` and one fixed line into the
// terminal (cmux or tmux only). With it, Claude Code does both itself, through its own API: nothing is typed, the
// terminal shows only that a handoff happened and a fresh session took the task over, and it works in any
// terminal. Orbit decides (its prompt hook blocks the request and carries it in the ledger); this mod only acts
// when Orbit's block says so, and only after it took the handoff (`cosmos-orbit handoff-claim`), so exactly one of
// the mod and Orbit's typist acts. Without Orbit installed it does nothing.

const ORBIT = ['/usr/bin/env', 'cosmos-orbit']
const FALLBACK_PREFIX = 'Orbit: handing off to a fresh context'
const FALLBACK_INFLIGHT = 'Orbit: a handoff to a fresh context is under way'

type OrbitReply = { ok: boolean; out: Record<string, unknown> }

async function orbit($: EngineInterface, args: string[]): Promise<OrbitReply> {
  try {
    const run = await $.process.run([...ORBIT, ...args], { timeoutMs: 10_000 })
    return { ok: run.exitCode === 0, out: JSON.parse(run.stdout || '{}') as Record<string, unknown> }
  } catch {
    return { ok: false, out: {} } // no Orbit on PATH, or it said nothing readable: stay out of the way
  }
}

const TAKEOVER_WAIT_MS = 20_000 // Orbit's typist gives up at 25 s and tells the user; the mod decides before it
const TAKEOVER_POLL_MS = 500

// The fresh session's SessionStart hook takes the task over; only then does the carry line mean anything. Submitted
// before (observed 2026-11-07 16:57: the fresh session started outside any repository and its hooks stayed silent),
// it reached a session holding no task, which then had no request to continue.
async function takenOver($: EngineInterface, task: string): Promise<boolean> {
  for (let waited = 0; waited < TAKEOVER_WAIT_MS; waited += TAKEOVER_POLL_MS) {
    if ((await orbit($, ['handoff-claim', '--session', '-', '--taken-over', task])).ok) return true
    await $.clock.sleep(TAKEOVER_POLL_MS)
  }
  return false
}

// The handoff this session took did not take effect: Orbit records why now (not at its typist's 25 s timeout) and
// tries again at the session's next stop, a bounded number of times. 2026-11-24 14:15 KST the ledger said only that
// the takeover timed out, and nothing tried again until the session had grown past 750k tokens.
async function failed($: EngineInterface, session: string, reason: string): Promise<void> {
  await orbit($, ['handoff-claim', '--session', session, '--failed', reason.slice(0, 180)])
}

// The prompt box is the person's. What Claude Code does with it (measured 2.1.355, 2026-12-23): a prompt the person
// sent and a hook blocked comes back into the box, about 20 ms after the hook returned, at its end and after a line
// break when they have typed since, a paste as its chip ("[Pasted text #1 +31 lines]"); a blocked prompt of anyone
// else (a helper, another session, a plugin) does not come back; and /clear leaves the box as it is, keys typed while
// it runs included. That day a helper's message started a handoff while the user was putting an answer together, and
// the mod emptied the box before its /clear: the answer was gone. So only a request that came back is ever taken out
// of the box, by its own text, never while they speak, and with a copy of what else stands there written first.
type Returned = { sent: string; before: string; shown?: string; at?: number }
let returned: Returned[] = []    // the person's requests Orbit blocked and carries, not yet taken out of the box
const CHIP = /\[[^\]\n]+ #\d+/    // a paste or an image, as the box shows it

const PERSON = ['composer', 'bridge', 'sdk']  // how a prompt the person sent arrives: here, from their phone, from an SDK host

async function boxText($: EngineInterface): Promise<string | undefined> {
  try {
    return (await $.prompt.read()).text
  } catch {
    return undefined // a Claude Code that cannot say
  }
}

function cameBack(row: Returned, box: string): void {
  const sent = row.sent.trimEnd()
  const lead = row.before ? row.before + '\n' : ''
  if (sent && box.endsWith(sent)) row.shown = sent
  else if (box.startsWith(lead) && CHIP.test(box.slice(lead.length))) row.shown = box.slice(lead.length)
  else return // another write, such as dictation
  row.at = box.length - row.shown.length
}

// `text` without the returned requests; the last place each stands when the box moved it.
function without(text: string, rows: Returned[], shownAs: (row: Returned) => string): string {
  for (const row of rows) {
    const shown = shownAs(row)
    const at = row.at !== undefined && text.startsWith(shown, row.at) ? row.at : text.lastIndexOf(shown)
    if (shown && at >= 0) text = text.slice(0, at).replace(/\n$/, '') + text.slice(at + shown.length)
  }
  return text
}

// Whatever is written into the box while the person speaks ends their dictation: the words after it are lost (measured
// 2.1.355; the box can still be empty then, so it does not tell). Orbit knows: the microphone and the screen.
async function speaking($: EngineInterface, session: string): Promise<boolean> {
  return (await orbit($, ['handoff-claim', '--speaking', '--session', session])).out.speaking === true
}

const SPEAKING_POLL_MS = 1_000
const LOOKS = 5

// Left in the box, one Enter would run a carried request a second time (measured 2.1.318). While the person speaks it
// waits there: the handoff goes on without it (/clear leaves the box and the dictation as they are), and a message sent
// meanwhile goes without the request (prompt.submit below).
async function takeOutReturned($: EngineInterface, session: string): Promise<void> {
  for (let look = 0; returned.length; look++) {
    const rows = returned
    const rest = (box: string) => without(box, rows, row => row.shown ?? row.sent.trimEnd())
    const box = await boxText($)
    if (box === undefined) return
    if (rest(box) === box) {
      returned = []
      return
    }
    if (await speaking($, session)) {
      $.clock.after(SPEAKING_POLL_MS, () => void takeOutReturned($, session))
      return
    }
    // Changed while Orbit looked: they may have begun to speak (a held key writes a space or two first), so it is asked
    // again; someone typing on and on is not speaking.
    if (look < LOOKS && (await boxText($)) !== box) continue
    if (rest(box).trim()) await keep($, session, box)
    await $.prompt.fill({ text: rest((await boxText($)) ?? box), mode: 'replace' })
    returned = returned.filter(row => !rows.includes(row))
  }
}

// The person's words are written to a file of theirs before the mod writes over the box: nothing it does wrong, and no
// crash in between, can lose them. Orbit names the folder (inside its private home) and keeps the last twenty.
let drafts = ''
async function keep($: EngineInterface, session: string, text: string): Promise<void> {
  if (!drafts) return
  try {
    await $.fs.write(drafts + '/' + session + '-' + (await $.clock.now()) + '.txt', text)
  } catch {
    // the handoff does not wait for a full disk
  }
}

async function handOff($: EngineInterface, session: string, task: string, carryLine: string, sent = ''): Promise<void> {
  handing = true
  leaving = session
  try {
    await handOffNow($, session, task, carryLine, sent)
  } finally {
    handing = false
    leaving = ''
  }
}

// Orbit gives the handoff it just started to exactly one: this mod, or its typist (then null).
async function take($: EngineInterface, session: string): Promise<{ task: string; carryLine: string } | null> {
  leaving = session
  const claim = await orbit($, ['handoff-claim', '--session', session])
  if (claim.ok && typeof claim.out.carry_line === 'string' && typeof claim.out.task === 'string') {
    return { task: claim.out.task, carryLine: claim.out.carry_line }
  }
  leaving = ''
  return null
}

// A command the mod runs waits until the session is idle. When a turn began after all, the /clear would run behind it,
// minutes later and unannounced, so it is not asked for: the turn goes on, and what was held goes to it. Claude
// Code says `busy` for a moment after the blocked prompt too, so it is given a little time.
async function working($: EngineInterface): Promise<boolean> {
  for (let look = 0; look < IDLE_LOOKS; look++) {
    try {
      if ((await $.session.info()).state?.status !== 'busy') return false
    } catch {
      return false // a Claude Code that cannot say
    }
    await $.clock.sleep(IDLE_GAP_MS)
  }
  return true
}
const IDLE_LOOKS = 10
const IDLE_GAP_MS = 200

// What Orbit held goes into the running turn: the person's request as their own words, exactly as they sent it; anything
// else, or a request others joined, under the plugin's name. Claude Code may keep it for the end of that turn (measured
// 2.1.355); Orbit then blocks it and hands off, and this mod's own prompt hook does not run for its own prompt, so the
// handoff is taken here. Refused otherwise, it goes back into the box, as a blocked prompt does.
async function giveBack($: EngineInterface, session: string, text: string, asUser: boolean): Promise<void> {
  let refused = ''
  try {
    const answer = await $.prompt.submit(asUser ? { text, asUser: true, wait: false } : { text, wait: false })
    if (typeof answer.drop === 'string') refused = answer.drop
  } catch (error) {
    refused = String(error)
  }
  if (!refused || refused.includes(inflight)) return
  if (refused.includes(prefix)) {
    if (leaving) return
    const claim = await take($, session)
    if (claim) await handOff($, session, claim.task, claim.carryLine, asUser ? text : '')
    return
  }
  const box = (await boxText($)) ?? ''
  await $.prompt.fill({ text: box ? box + '\n' + text : text, mode: 'replace' })
  $.ui.toast('Orbit: your message is back in the input; press Enter to send it (' + refused.slice(0, 80) + ')')
}

async function handOffNow($: EngineInterface, session: string, task: string, carryLine: string, sent: string): Promise<void> {
  $.ui.toast('Orbit: handing off to a fresh session')
  try {
    await takeOutReturned($, session)
    if (await working($)) {
      const held = await orbit($, ['handoff-claim', '--session', session, '--release', 'a turn began before the /clear; the request went into it'])
      leaving = ''                                       // from here on a message is let through again
      if (typeof held.out.text === 'string') {
        const asUser = held.out.as_user === true
        void giveBack($, session, asUser && sent ? sent : held.out.text, asUser).catch(() => undefined)
      }
      $.ui.toast('Orbit: the session went back to work; what you sent goes to it, and the handoff follows later')
      return
    }
    const before = (await boxText($)) ?? ''
    const count = sentByPerson
    await $.command.run({ command: 'clear', args: '' })
    // Measured: /clear leaves the box alone. Should a later Claude Code empty it, the draft is put back.
    const after = (await boxText($)) ?? ''
    if (before.trim() && !after.trim() && count === sentByPerson) {
      await keep($, session, before)
      await $.prompt.fill({ text: before, mode: 'replace' })
    }
  } catch (error) {
    // The request stays carried; Orbit tries again at the next stop, then asks the user to type /clear.
    await failed($, session, 'the /clear was refused: ' + String(error).slice(0, 120))
    $.ui.toast('Orbit: the handoff did not start (' + String(error).slice(0, 80) + '); Orbit tries again at the next stop')
    return
  }
  if (!(await takenOver($, task))) {
    // Nothing is submitted: the request stays in Orbit's ledger (`cosmos-orbit brief <task>` shows it).
    await failed($, session, 'no fresh session took the task over within ' + TAKEOVER_WAIT_MS / 1000 + ' s of the /clear')
    $.ui.toast('Orbit: the fresh session did not take the task over; the request stays carried (cosmos-orbit brief ' + task + ')')
    return
  }
  try {
    await $.prompt.submit({ text: carryLine })
    $.ui.toast('Orbit: a fresh session took the task over')
  } catch (error) {
    $.ui.toast('Orbit: the carried request was not submitted (' + String(error).slice(0, 80) + ')')
  }
}

// A draft the person walked away from would hold the handoff for as long as it stands. Left alone for two minutes, it
// goes along: Orbit is asked to start the handoff that waits, and the draft stands in the fresh session's input as they
// left it, unsent. Reading the box costs no process; Orbit is asked once per two minutes, and only while a draft stands.
const LOOK_MS = 30_000
const STILL_LOOKS = 4             // two minutes
let still = { text: '', cursor: 0, looks: 0 }
let handing = false

async function lookAtDraft($: EngineInterface): Promise<void> {
  const box = await $.prompt.read()
  if (!box.text.trim() || box.text !== still.text || box.cursor !== still.cursor) {
    still = { text: box.text, cursor: box.cursor, looks: 0 }
    return
  }
  still.looks += 1
  if (still.looks < STILL_LOOKS || handing) return
  still.looks = 0
  const session = await $.session.id()
  if (!session) return
  const claim = await orbit($, ['handoff-claim', '--still', '--session', session])
  if (!claim.ok || typeof claim.out.carry_line !== 'string' || typeof claim.out.task !== 'string') return
  await handOff($, session, claim.out.task, claim.out.carry_line)
}

let leaving = ''                 // the session a handoff is under way in, from Orbit's block to the end of the handoff
let sentByPerson = 0             // prompts the person sent: a box they emptied themselves is not put back
let looking = false
let greeted = ''                 // the session this mod last told Orbit it is loaded in
let prefix = FALLBACK_PREFIX     // how Orbit's block reason starts (Orbit says so at --hello)
let inflight = FALLBACK_INFLIGHT // … and how it starts for a message that joins a handoff under way

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const result = await next(e)
    if (!looking) {
      looking = true
      $.clock.every(LOOK_MS, () => void lookAtDraft($).catch(() => undefined))
    }
    return result
  })
  on('prompt.change', async (_, e, next) => {
    if (e.origin.kind === 'engine') for (const row of returned) if (row.at === undefined) cameBack(row, e.text)
    return next(e)
  })
  on('prompt.submit', async ($, e, next) => {
    const session = await $.session.id()
    if (session && session !== greeted) {
      greeted = session
      const hello = await orbit($, ['handoff-claim', '--hello', '--session', session])
      if (hello.ok && typeof hello.out.handoff_prefix === 'string') prefix = hello.out.handoff_prefix
      if (hello.ok && typeof hello.out.inflight_prefix === 'string') inflight = hello.out.inflight_prefix
      if (hello.ok && typeof hello.out.drafts === 'string') drafts = hello.out.drafts
    }
    // Someone else's prompt arrives while the person is typing: Orbit is told first, and starts no handoff on it. Never
    // said of a request the person sent: a fast typist's next words are in the box before this hook reads it (measured),
    // and that request hands off. Reading the box costs no process; one runs only when there is a draft.
    const mine = e.origin?.kind === 'composer'
    const theirs = e.origin !== undefined && !PERSON.includes(e.origin.kind)
    // A teammate's message or a background task's notification that waited in the queue starts a turn 20 to 90 ms after
    // the request was blocked, and the /clear waited behind that turn. Orbit carries it along. Its prompt hook would not
    // do: it does not run for a teammate's message.
    if (session && theirs && leaving === session && e.text.trim()) {
      const carried = await orbit($, ['handoff-claim', '--session', session, '--inflight', e.text])
      if (carried.out.carried === true) return { drop: inflight + '; this message goes with it to the fresh session.' }
    }
    if (session && theirs && (await boxText($))?.trim()) {
      const told = await orbit($, ['handoff-claim', '--typing', '--session', session])
      if (told.out.waits === true) $.ui.toast('Orbit: a fresh session waits for what you are writing; send it and it goes there')
    }
    if (mine) {
      sentByPerson += 1
      if (returned.length) {
        // Sent before the returned request could be taken out of the box: it is carried already, so only the rest goes.
        const rest = without(e.text, returned, row => row.sent.trimEnd()).trim()
        if (rest && rest !== e.text.trim()) {
          returned = []
          e = { ...e, text: rest }
        }
      }
    }
    const result = await next(e)
    if (mine && typeof result.drop === 'string' && result.drop.includes(inflight)) {
      returned.push({ sent: e.text, before: (await boxText($)) ?? '' })
      $.clock.after(200, () => void takeOutReturned($, session ?? ''))
      return result
    }
    // Claude Code wraps a settings hook's reason: "UserPromptSubmit operation blocked by hook:\n<reason>\n\nOriginal
    // prompt: …" (measured 2.1.318), so the reason is looked for inside the drop, not at its start.
    if (typeof result.drop !== 'string' || !result.drop.includes(prefix) || !session) return result
    const claim = await take($, session)
    if (!claim) return result // the typist has it, or nothing waits
    const { task, carryLine } = claim
    if (mine) returned.push({ sent: e.text, before: (await boxText($)) ?? '' })
    // Not here: a command run inside a hook the turn waits on is refused. Once this hook returned, the session is
    // idle (the request was blocked) and the clear runs.
    $.clock.after(200, () => void handOff($, session, task, carryLine, mine ? e.text : ''))
    return result
  })
}
