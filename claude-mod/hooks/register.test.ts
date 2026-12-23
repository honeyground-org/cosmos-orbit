import { expect, mock, test } from 'claude-code/testing'

// Run with `claude plugin test claude-mod`. No model, no Orbit and no terminal: Orbit's answers and the prompt box are
// played by the hooks beneath the mod. The box behaves as Claude Code's was measured to (2.1.355, 2026-12-23): a
// prompt the person sent and a hook blocked comes back into it, after a line break when they have typed since; a
// blocked prompt of anyone else does not; /clear leaves it as it is.

const PREFIX = 'Orbit: handing off to a fresh context'
const HELPER = '<agent-message from="helper">The tests pass.</agent-message>'

type Sender = { text: string; origin: { kind: string; name?: string } }
type World = {
  box: string          // what the prompt box holds
  calls: string[]      // what the mod asked Orbit, and what it did, in order
  submitted: string[]  // prompts the mod submitted
  shown?: string       // how a returned request reads in the box, when not as sent (a paste is a chip)
  duringHook?: string  // typed while Orbit's hook decides
  onSettle?: () => void
  speaking?: boolean   // the person speaks into the session: what Orbit answers
  waits?: boolean      // a handoff waits for a draft left alone (--still)
  clearEmpties?: boolean  // a Claude Code whose /clear empties the box
  files?: string[]     // what the mod wrote to a file
  heard?: string[]     // prompts as they reached Orbit
  busy?: boolean       // a turn runs in the session
  inflight?: string[]  // messages Orbit was asked to carry with the handoff under way
  held?: { text: string | null; as_user: boolean }  // what Orbit gives back when the handoff ends before it began
  refuses?: boolean    // Claude Code does not take a plugin's prompt
  ended?: boolean      // the turn ended before the plugin's prompt entered: Orbit hands off on it
  over?: boolean       // Orbit has no handoff under way: it carries nothing
}

function play(on: any, world: World) {
  const clock = mock.clock(on)
  let typing = false
  on('session.id', () => ({ value: 'session-1' }))
  on('session.info', () => ({ value: { state: { status: world.busy ? 'busy' : 'idle' } } }))
  on('ui.toast', () => ({ value: undefined }))
  on('prompt.change', (_: unknown, e: { text: string }) => ({ text: e.text }))
  on('prompt.read', () => ({ value: { text: world.box, cursor: world.box.length } }))
  on('prompt.fill', (_: unknown, e: { text: string }) => {
    world.calls.push('fill:' + e.text)
    world.box = e.text
    return { isFilled: true, text: e.text, cursor: e.text.length }
  })
  on('session.start', () => ({ cwd: '/work' }))
  on('fs.write', (_: unknown, e: { path: string; text: string }) => {
    world.files = [...(world.files ?? []), e.path + '|' + e.text]
    return { value: undefined }
  })
  on('command.run', (_: unknown, e: { command: string }) => {
    world.calls.push(e.command)
    if (world.clearEmpties) world.box = ''
    return { text: '' }
  })
  on('process.run', (_: unknown, e: { argv?: string[] }) => {
    const argv = (e.argv ?? []).slice(3)
    const said = (out: object, exitCode = 0) => ({ value: { exitCode, stdout: JSON.stringify(out), stderr: '' } })
    if (argv.includes('--hello')) return said({ hello: true, handoff_prefix: PREFIX, drafts: '/orbit/drafts' })
    if (argv.includes('--speaking')) return said({ speaking: world.speaking === true })
    if (argv.includes('--still')) {
      world.calls.push('still')
      return world.waits ? said({ claimed: true, task: 'task-1', carry_line: 'CARRY' }) : said({ claimed: false, reason: 'no_handoff' }, 1)
    }
    if (argv.includes('--typing')) {
      typing = true
      world.calls.push('typing')
      return said({ typing: true })
    }
    if (argv.includes('--taken-over')) return said({ taken_over: true })
    if (argv.includes('--failed')) {
      world.calls.push('failed:' + argv[argv.length - 1])
      return said({ recorded: true })
    }
    if (argv.includes('--release')) {
      world.calls.push('release')
      return said({ released: true, ...world.held })
    }
    if (argv.includes('--inflight')) {
      if (world.over) return said({ carried: false }, 1)
      world.inflight = [...(world.inflight ?? []), argv[argv.length - 1]]
      return said({ carried: true })
    }
    world.calls.push('claim')
    return said({ claimed: true, task: 'task-1', carry_line: 'CARRY' })
  })
  on('prompt.submit', async (_: unknown, e: Sender & { origin?: { asUser?: boolean }; wait?: boolean }) => {
    if (e.origin?.kind === 'plugin' && e.text !== 'CARRY') {
      if (world.refuses) return { drop: 'a Stop stands' }
      if (world.ended) {
        world.busy = false
        return { drop: 'UserPromptSubmit operation blocked by hook:\n' + PREFIX + ' (context 332k tokens).' }
      }
      world.submitted.push((e.origin.asUser ? 'user: ' : 'plugin: ') + e.text)
      return { text: e.text }
    }
    if (e.text === 'CARRY') {
      world.submitted.push(e.text)
      return { text: e.text }
    }
    world.heard = [...(world.heard ?? []), e.text]
    if (world.duringHook) world.box = world.duringHook
    if (typing) {
      typing = false
      return { text: e.text, origin: e.origin }      // Orbit defers: the prompt goes through
    }
    return { drop: 'UserPromptSubmit operation blocked by hook:\n' + PREFIX + ' (context 332k tokens).\n\nOriginal prompt: ' + e.text }
  })
  return clock
}

async function send($: any, clock: { advance: (ms: number) => Promise<void> }, world: World, prompt: Sender) {
  const answer = await $.prompt.submit({ ...prompt, wait: false })
  if (answer.drop && prompt.origin.kind === 'composer') {
    world.box = (world.box ? world.box + '\n' : '') + (world.shown ?? prompt.text)
    await $.prompt.change({ text: world.box, cursor: world.box.length, origin: { kind: 'engine' } })
  }
  world.onSettle?.()
  await clock.advance(200)
  await clock.advance(1000)
  return answer
}

const helper: Sender = { text: HELPER, origin: { kind: 'peer-send-message' } }
const person = (text: string): Sender => ({ text, origin: { kind: 'composer' } })
const world = (more: Partial<World> = {}): World => ({ box: '', calls: [], submitted: [], ...more })

test('a helper message over a draft: Orbit is told, nothing is cleared, the draft stays', async ($, on) => {
  const w = world({ box: 'the answer I am still' })
  const answer = await send($, play(on, w), w, helper)
  expect(answer.drop).toBeUndefined()
  expect(w.box).toBe('the answer I am still')
  expect(w.calls).toEqual(['typing'])
})

test('an empty box: the helper message hands off as before (control)', async ($, on) => {
  const w = world()
  await send($, play(on, w), w, helper)
  expect(w.calls.filter(call => call !== 'fill:')).toEqual(['claim', 'clear'])
  expect(w.submitted).toEqual(['CARRY'])
})

test('typing begins after the block: the handoff goes on and the draft goes with it', async ($, on) => {
  const w = world()
  w.onSettle = () => { w.box = 'just began' }
  await send($, play(on, w), w, helper)
  expect(w.calls).toEqual(['claim', 'clear'])
  expect(w.box).toBe('just began')
  expect(w.submitted).toEqual(['CARRY'])
})

test('the person\'s own request comes back into the box and is taken out, once (control)', async ($, on) => {
  const w = world()
  await send($, play(on, w), w, person('Add CSV export\nfor the report'))
  expect(w.calls).toEqual(['claim', 'fill:', 'clear'])
  expect(w.box).toBe('')
  expect(w.submitted).toEqual(['CARRY'])
})

test('what they typed after sending it stays, before and after the returned request', async ($, on) => {
  const w = world({ duringHook: 'and also' })
  w.onSettle = () => { w.box += ' the totals' }
  await send($, play(on, w), w, person('Add CSV export'))
  expect(w.box).toBe('and also the totals')
})

test('the next words are in the box before the hook reads it: their request still hands off', async ($, on) => {
  const w = world({ box: 'and al', duringHook: 'and also' })
  await send($, play(on, w), w, person('Add CSV export'))
  expect(w.calls).toEqual(['claim', 'fill:and also', 'clear'])
  expect(w.box).toBe('and also')
})

test('a pasted request comes back as a chip and is taken out too', async ($, on) => {
  const w = world({ shown: '[Pasted text #1 +31 lines] do this' })
  w.onSettle = () => { w.box += 'next' }
  await send($, play(on, w), w, person('<pasted_content id="a1">\nline 1\n</pasted_content> do this'))
  expect(w.box).toBe('next')
})

test('while the person speaks nothing is written into the box; the request is taken out once they stop', async ($, on) => {
  const w = world({ speaking: true })
  const clock = play(on, w)
  await send($, clock, w, person('Add CSV export'))
  expect(w.calls).toEqual(['claim', 'clear'])           // the handoff goes on: /clear leaves the dictation running
  expect(w.submitted).toEqual(['CARRY'])
  w.box += ' and the totals'                            // the words arrive
  await clock.advance(3000)
  expect(w.box).toBe('Add CSV export and the totals')
  w.speaking = false
  await clock.advance(1000)
  expect(w.box).toBe(' and the totals')
  expect(w.files?.length).toBe(1)                       // kept in a file before the box was written over
  expect(w.files?.[0]).toContain('/orbit/drafts/session-1-')
  expect(w.files?.[0]).toContain('|Add CSV export and the totals')
})

test('sent before the request could be taken out: only the rest goes', async ($, on) => {
  const w = world({ speaking: true })
  const clock = play(on, w)
  await send($, clock, w, person('Add CSV export'))
  w.box = ''
  await ($ as any).prompt.submit({ ...person('Add CSV export\nand the totals'), wait: false })
  expect(w.heard?.at(-1)).toBe('and the totals')
})

async function start($: any, clock: { advance: (ms: number) => Promise<void> }, looks: number, each?: () => void) {
  await $.session.start({ source: 'startup', cwd: '/work' })
  for (let i = 0; i < looks; i++) {
    each?.()
    await clock.advance(30_000)
  }
  await clock.advance(1000)
}

test('a draft left alone for two minutes goes along with the handoff that waits, unsent', async ($, on) => {
  const w = world({ box: 'half an answer', waits: true })
  const clock = play(on, w)
  await start($, clock, 4)
  expect(w.calls).toEqual([])                           // seen first at 30 s: not two minutes yet
  await clock.advance(30_000)
  await clock.advance(1000)
  expect(w.calls).toEqual(['still', 'clear'])
  expect(w.box).toBe('half an answer')
  expect(w.submitted).toEqual(['CARRY'])
})

test('a draft that keeps changing, or an empty box, is never asked about (control)', async ($, on) => {
  const w = world({ box: 'a', waits: true })
  const clock = play(on, w)
  await start($, clock, 12, () => { w.box += 'b' })
  expect(w.calls).toEqual([])
  w.box = ''
  await clock.advance(300_000)
  expect(w.calls).toEqual([])
})

test('no handoff waits: the draft stays and nothing is cleared (control)', async ($, on) => {
  const w = world({ box: 'half an answer' })
  const clock = play(on, w)
  await start($, clock, 5)
  expect(w.calls).toEqual(['still'])
  expect(w.box).toBe('half an answer')
})

test('should /clear empty the box, the draft is put back', async ($, on) => {
  const w = world({ clearEmpties: true })
  w.onSettle = () => { w.box = 'just began' }
  await send($, play(on, w), w, helper)
  expect(w.box).toBe('just began')
  expect(w.files?.[0]).toContain('|just began')
})

const notice: Sender = { text: '<task-notification>the build finished</task-notification>', origin: { kind: 'task-notification' } }

test('a notification that waited behind the blocked request starts no turn: it goes along with the handoff', async ($, on) => {
  const w = world()
  const clock = play(on, w)
  const answer = await $.prompt.submit({ ...person('add csv'), wait: false })
  expect(answer.drop).toContain(PREFIX)
  for (const origin of [{ kind: 'task-notification' }, { kind: 'peer' }]) {
    const next = await $.prompt.submit({ ...notice, origin, wait: false })   // before the mod's own 200 ms are over
    expect(next.drop).toContain('under way')
  }
  expect(w.heard).toEqual(['add csv'])
  expect(w.inflight).toEqual([notice.text, notice.text])
  await clock.advance(200)
  await clock.advance(1000)
  expect(w.calls.filter(call => call !== 'fill:')).toEqual(['claim', 'clear'])
  expect(w.submitted).toEqual(['CARRY'])
})

test('a notification with no handoff under way, or one Orbit does not carry, goes through (control)', async ($, on) => {
  const w = world({ over: true })
  const clock = play(on, w)
  await $.prompt.submit({ ...notice, wait: false })
  expect(w.inflight).toBeUndefined()
  expect(w.heard).toEqual([notice.text])
  await clock.advance(200)
  await clock.advance(1000)
  await $.prompt.submit({ ...person('add csv'), wait: false })
  await $.prompt.submit({ ...notice, wait: false })
  expect(w.heard).toEqual([notice.text, 'add csv', notice.text])
})

async function overtaken($: any, on: any, w: World, prompt: Sender) {
  const clock = play(on, w)
  await send($, clock, w, prompt)
  for (let i = 0; i < 12; i++) await clock.advance(200)
}

test('a turn began before the /clear: it is not asked for, and the request goes into that turn as the person sent it', async ($, on) => {
  const w = world({ busy: true, held: { text: 'add csv [cut', as_user: true } })
  await overtaken($, on, w, person('add csv, and all of the rest'))
  expect(w.calls).toEqual(['claim', 'fill:', 'release'])
  expect(w.submitted).toEqual(['user: add csv, and all of the rest'])
  expect(w.box).toBe('')
})

test('…what others sent goes under the plugin\'s name, and Orbit\'s own continuation nowhere', async ($, on) => {
  const w = world({ busy: true, held: { text: '[orbit] held: ' + HELPER, as_user: false } })
  await overtaken($, on, w, helper)
  expect(w.calls).toEqual(['claim', 'release'])
  expect(w.submitted).toEqual(['plugin: [orbit] held: ' + HELPER])
})

test('…a request with no text to give back submits nothing (control)', async ($, on) => {
  const w = world({ busy: true, held: { text: null, as_user: false } })
  await overtaken($, on, w, helper)
  expect(w.submitted).toEqual([])
})

test('…kept until that turn ended, it hands off, and the mod takes that handoff itself', async ($, on) => {
  const w = world({ busy: true, ended: true, held: { text: 'add csv', as_user: true } })
  await overtaken($, on, w, person('add csv'))
  expect(w.calls).toEqual(['claim', 'fill:', 'release', 'claim', 'clear'])
  expect(w.submitted).toEqual(['CARRY'])
  expect(w.box).toBe('')
})

test('…refused by Claude Code, the request is back in the box, after what they typed since', async ($, on) => {
  const w = world({ busy: true, refuses: true, held: { text: 'add csv', as_user: true } })
  await overtaken($, on, w, person('add csv'))
  expect(w.box).toBe('add csv')
  expect(w.submitted).toEqual([])
})

test('the blocked prompt still counts as work for a moment: the /clear waits for it (control)', async ($, on) => {
  const w = world({ busy: true })
  const clock = play(on, w)
  await $.prompt.submit({ ...helper, wait: false })
  await clock.advance(200)
  await clock.advance(200)
  w.busy = false
  for (let i = 0; i < 4; i++) await clock.advance(200)
  await clock.advance(1000)
  expect(w.calls).toEqual(['claim', 'clear'])
  expect(w.submitted).toEqual(['CARRY'])
})
