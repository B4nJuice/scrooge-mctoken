import { expect, test } from 'claude-code/testing'

const PANE = {
  plugin: 'scrooge-mctoken',
  component: 'Pane',
  requestId: 'scrooge',
  props: { title: 'Scrooge McToken', isFocused: false, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 40 }, view: {} },
} as const

const STATUS = {
  version: '0.1.0',
  project: { root: '/repo', installed: true, guard: true },
  coder: { chain: ['kilo/nvidia/nemotron-3-ultra-550b-a55b:free', 'kilo/kilo-auto/free'], max_turns: 60 },
  proxy: { url: 'http://127.0.0.1:8082', up: true },
  safety: [],
  providers: [{ id: 'kilo', name: 'Kilo', allowed: true, key: false, key_optional: true, limits: '~200 requests/hour per IP. More.' }],
  tools: [{ id: 'rtk', name: 'RTK', kind: 'hook', enabled: true, project: true, global: false, missing: [] }],
  live: { state: 'running', task: 't1', model: 'kilo/x:free', started: 0, steps: 3, commands: [['pytest -q', true]] },
  today: { runs: 2, ok: 2, rate_limited: 1, coder_tokens_in: 120000, coder_tokens_out: 3000 },
}

test('the panel shows the coder chain, live commands, tokens and tools', async ($, on) => {
  on('clock.now', () => ({ value: 10_000 }))
  on('clock.every', () => ({ value: undefined }))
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
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find({ type: 'Text', text: /nemotron-3-ultra/ })).toBeDefined()
    expect((await ui.find({ type: 'Text', text: /pytest -q/ }))?.text).toContain('✓')
    expect((await ui.find({ type: 'Text', text: /Free coder/ }))?.text).toContain('120k in')
    expect(await ui.find({ type: 'Text', text: /rtk/ })).toBeDefined()
    await ui.unmount()
  }
})

test('/scrooge-key never asks for the key in the chat', async ($, on) => {
  on('command.register', () => ({ value: { command: 'x' } }))
  const r = await $.command.run({ command: 'scrooge-key', args: 'nvidia_nim' })
  expect(r.text).toContain('! scrooge key nvidia_nim')
})
