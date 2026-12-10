import { expect, test } from 'claude-code/testing'

const BAND = { plugin: 'scrooge-mctoken', component: 'AbovePrompt', props: { hasSurvey: false } } as const

const STATUS = {
  version: '0.1.0',
  project: { root: '/repo', installed: true, guard: true },
  coder: { chain: ['kilo/nvidia/nemotron-3-ultra-550b-a55b:free', 'kilo/kilo-auto/free'], max_turns: 60, mode: 'free' as const, paid_model: 'claude-sonnet-5-5' },
  proxy: { url: 'http://127.0.0.1:8082', up: true },
  safety: [],
  providers: [{ id: 'kilo', name: 'Kilo', allowed: true, key: false, key_optional: true, limits: '~200 requests/hour per IP. More.' }],
  tools: [{ id: 'rtk', name: 'RTK', kind: 'hook', enabled: true, project: true, global: false, missing: [] }],
  live: { state: 'running', task: 't1', model: 'kilo/x:free', started: 0, steps: 3, commands: [['pytest -q', true]] },
  periods: { today: { runs: 2, ok: 2, rate_limited: 1, coder_tokens_in: 120000, coder_tokens_out: 3000 }, '7d': { runs: 2, ok: 2, rate_limited: 1, coder_tokens_in: 120000, coder_tokens_out: 3000 }, '30d': { runs: 2, ok: 2, rate_limited: 1, coder_tokens_in: 120000, coder_tokens_out: 3000 }, all: { runs: 2, ok: 2, rate_limited: 1, coder_tokens_in: 120000, coder_tokens_out: 3000 }, chat: { runs: 2, ok: 2, rate_limited: 1, coder_tokens_in: 120000, coder_tokens_out: 3000 } },
}

test('the overlay shows who works, the live delegation and tokens per period, and /scrooge hides it', async ($, on) => {
  on('clock.now', () => ({ value: 10_000 }))
  on('clock.every', () => ({ value: undefined }))
  on('session.usage', () => ({ value: { startedAt: 5_000, context: { tokens: 0, window: 200_000 }, rateLimits: [], cost: { usd: 1.5 } } }))
  on('command.register', () => ({ value: { command: 'x' } }))
  on('process.run', (_, e) =>
    e.argv[1] === 'status'
      ? { value: { exitCode: 0, stdout: JSON.stringify(STATUS), stderr: '' } }
      : { value: { exitCode: 1, stdout: '', stderr: 'no ccusage in tests' } },
  )
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: '/repo', surface: 'terminal', isInteractive: true })
  for (let i = 0; i < 50; i++) await Promise.resolve() // let the void refresh() land
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface })
    expect(await ui.find({ type: 'Text', text: /Free model working/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /working x:free/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /pytest -q/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /this chat/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /^123k \$0$/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /^0 ~\$1\.50$/ })).toBeDefined() // this chat's Claude cost from session.usage
    await ui.unmount()
  }
  expect((await $.command.run({ command: 'scrooge', args: '' })).text).toContain('hidden')
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /Free coder/ })).toBeUndefined()
  await ui.unmount()
})

test('/scrooge-key never asks for the key in the chat', async ($, on) => {
  on('command.register', () => ({ value: { command: 'x' } }))
  const r = await $.command.run({ command: 'scrooge-key', args: 'nvidia_nim' })
  expect(r.text).toContain('! scrooge key nvidia_nim')
})

test('overlay loads even when session.usage rejects at startup', async ($, on) => {
  on('clock.now', () => ({ value: 10_000 }))
  on('clock.every', () => ({ value: undefined }))
  // session.usage rejects - simulating no session yet
  on('session.usage', () => { throw new Error('no session yet') })
  on('command.register', () => ({ value: { command: 'x' } }))
  on('process.run', (_, e) =>
    e.argv[1] === 'status'
      ? { value: { exitCode: 0, stdout: JSON.stringify(STATUS), stderr: '' } }
      : { value: { exitCode: 1, stdout: '', stderr: 'no ccusage in tests' } },
  )
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: '/repo', surface: 'terminal', isInteractive: true })
  for (let i = 0; i < 50; i++) await Promise.resolve() // let the void refresh() land
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  // Should still show "Free model working" from the live status, not stuck on loading
  expect(await ui.find({ type: 'Text', text: /Free model working/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /loading `scrooge status`/ })).toBeUndefined()
  await ui.unmount()
})

test('overlay shows Sonnet working when live.model is a paid claude/ model', async ($, on) => {
  on('clock.now', () => ({ value: 10_000 }))
  on('clock.every', () => ({ value: undefined }))
  on('session.usage', () => ({ value: { startedAt: 5_000, context: { tokens: 0, window: 200_000 }, rateLimits: [], cost: { usd: 1.5 } } }))
  on('command.register', () => ({ value: { command: 'x' } }))
  const sonnetStatus = { ...STATUS, coder: { ...STATUS.coder, mode: 'adaptive' as const }, live: { ...STATUS.live, model: 'claude/claude-sonnet-5-5', steps: 5 } }
  on('process.run', (_, e) =>
    e.argv[1] === 'status'
      ? { value: { exitCode: 0, stdout: JSON.stringify(sonnetStatus), stderr: '' } }
      : { value: { exitCode: 1, stdout: '', stderr: 'no ccusage in tests' } },
  )
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: '/repo', surface: 'terminal', isInteractive: true })
  for (let i = 0; i < 50; i++) await Promise.resolve() // let the void refresh() land
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /Sonnet working/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /paid, cheap/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /claude-sonnet-5-5/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /mode adaptive \(claude-sonnet-5-5\)/ })).toBeDefined()
  await ui.unmount()
})
