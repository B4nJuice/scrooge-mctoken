import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Chat, Live, Period, Spend, Status, Tally, Usage } from '../types'

// Bump a shape tag when that value's fields change: it declines what an older version stored.
const status = atom({ plugin: 'scrooge-mctoken', key: 'status' } as const, null, { shape: 'status-3' })
const usage = atom({ plugin: 'scrooge-mctoken', key: 'usage' } as const, null, { shape: 'usage-2' })
const chat = atom({ plugin: 'scrooge-mctoken', key: 'chat' } as const, null, { shape: 'chat-1' })
const message = atom({ plugin: 'scrooge-mctoken', key: 'message' } as const, '')
const busy = atom({ plugin: 'scrooge-mctoken', key: 'busy' } as const, false)
const hidden = atom({ plugin: 'scrooge-mctoken', key: 'hidden' } as const, false)

type $T = EngineInterface

const ANSI = /\x1b\[[0-9;]*m/g
const clean = (s: string) => s.replace(ANSI, '').trim()
const kTokens = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : `${n}`)
const short = (model: string | null | undefined) => (model ?? '-').split('/').slice(1).join('/') || '-'
const usd = (n: number) => `$${n < 10 ? n.toFixed(2) : Math.round(n)}`
const pad = (n: number) => String(n).padStart(2, '0')
const ymd = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
const COLUMNS: Array<[Period | 'chat', string]> = [['chat', 'this chat'], ['today', 'today'], ['7d', '7 days'], ['30d', '30 days'], ['all', 'all time']]

const COMMANDS: Record<string, string> = {
  scrooge: 'Scrooge McToken: show or hide the overlay above the prompt. Args: status | tools | providers | models [provider] | health | last | usage',
  'scrooge-switch': 'Change the free coder model (tested first): /scrooge-switch <provider/model>',
  'scrooge-tool': 'Toggle a toolkit tool: /scrooge-tool enable|disable <id> [--global]',
  'scrooge-guard': "Turn the architect's source-edit guard on or off: /scrooge-guard on|off",
  'scrooge-key': 'How to add a provider API key without pasting it in the chat',
  'scrooge-mode': 'Free models only, or adaptive: Sonnet (paid, faster) when Claude picks it for a task or when every free model failed. Args: /scrooge-mode free|adaptive',
}
const PASSTHROUGH = new Set(['status', 'tools', 'providers', 'models', 'health', 'last', 'usage'])

let seen = '' // last live.json state we reacted to
let startedAt = 0

async function scrooge($: $T, args: string[], timeoutMs = 60_000): Promise<{ code: number; out: string }> {
  try {
    const r = await $.process.run(['scrooge', ...args], { timeoutMs })
    return { code: r.exitCode, out: clean(`${r.stdout}\n${r.stderr}`) }
  } catch (err) {
    return { code: 127, out: `scrooge could not run (${String(err)}). Is it installed and on PATH?` }
  }
}

async function refresh($: $T): Promise<void> {
  const c = await read($, chat)
  try {
    const r = await scrooge($, ['status', '--json', ...(c ? ['--since', String(c.startedAt / 1000)] : [])], 20_000)
    if (r.code !== 0) {
      await update($, message, () => `status failed: ${r.out.split('\n').slice(-1)[0] ?? 'unknown error'}`)
      return
    }
    const data = JSON.parse(r.out) as Status
    await update($, status, () => data)
  } catch (err) {
    await update($, message, () => `status failed: ${String(err)}`)
  }
}

async function refreshUsage($: $T): Promise<void> {
  const r = await scrooge($, ['usage', 'daily', '--json'], 180_000)
  if (r.code !== 0) return
  try {
    const days = (JSON.parse(r.out).daily ?? []) as Array<Record<string, number | string>>
    const now = new Date(await $.clock.now())
    // Local calendar days, as ccusage's `period` and `scrooge status` count them.
    const from = (back: number) => ymd(new Date(now.getFullYear(), now.getMonth(), now.getDate() - back))
    const sum = (since: string): Spend =>
      days
        .filter(d => String(d.period ?? d.date ?? '') >= since)
        .reduce<Spend>((a, d) => ({ tokens: a.tokens + Number(d.totalTokens ?? 0), cost: a.cost + Number(d.totalCost ?? 0) }), { tokens: 0, cost: 0 })
    const u: Usage = { today: sum(from(0)), '7d': sum(from(6)), '30d': sum(from(29)), all: sum('') }
    await update($, usage, () => u)
  } catch {
    // ccusage output changed or was cut: keep the last good value
  }
}

// Cheap poll of .scrooge/live.json: live progress in the panel, toasts when a delegation ends.
async function poll($: $T): Promise<void> {
  const st = await read($, status)
  const root = st?.project.root
  let live: Live | null = null
  try {
    live = JSON.parse(await $.fs.read(root ? `${root}/.scrooge/live.json` : '.scrooge/live.json')) as Live
  } catch {
    return
  }
  const key = `${live.task}:${live.state}:${live.finished ?? live.steps ?? 0}`
  if (key === seen) return
  const wasRunning = seen.includes(':running:')
  seen = key
  if (st) await update($, status, s => (s ? { ...s, live } : s))
  if (live.state === 'done' && (wasRunning || (live.finished ?? 0) * 1000 > startedAt)) {
    const secs = live.seconds ?? 0
    const free = live.coder_tokens ? `, ${kTokens(live.coder_tokens.input)} free tokens` : ''
    if (live.status === 'OK') $.ui.toast(`Scrooge: task done in ${secs}s on ${short(live.model)}${free}`)
    else if (live.status === 'QUOTA') $.ui.toast('Scrooge: every free model is rate-limited. Stopped, nothing paid.')
    else $.ui.toast(`Scrooge: task ${live.status ?? 'ended'} after ${secs}s (see report)`)
    void refresh($)
  }
}

// This chat's Claude spend restarts with the session (and at /clear); a reload keeps it.
async function startChat($: $T): Promise<void> {
  const s = await $.session.usage()
  await update($, chat, c => (c?.startedAt === s.startedAt ? c : { startedAt: s.startedAt, tokens: 0, cost: s.cost?.usd ?? 0 }))
}

async function act($: $T, args: string[], timeoutMs?: number): Promise<string> {
  await update($, busy, () => true)
  await update($, message, () => `running: scrooge ${args.join(' ')}`)
  const r = await scrooge($, args, timeoutMs)
  const last = r.out.split('\n').filter(Boolean).slice(-1)[0] ?? ''
  await update($, message, () => (r.code === 0 ? last : `failed: ${last}`))
  await update($, busy, () => false)
  await refresh($)
  return r.out
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    startedAt = await $.clock.now()
    for (const [name, description] of Object.entries(COMMANDS)) {
      await $.command.register({ name, description })
    }
    // Register timers first so status loads even if startChat fails
    $.clock.every(2_000, () => void poll($))
    $.clock.every(30_000, async () => {
      const c = await read($, chat)
      if (!c) {
        try { await startChat($) } catch {}
      }
      void refresh($)
    })
    $.clock.every(300_000, () => void refreshUsage($))
    // Try startChat after timers are set up; failure only leaves chat null
    try { await startChat($) } catch {}
    void refresh($)
    void refreshUsage($)
    return started
  })

  // Every Claude turn's tokens, subagents' too, add to this chat.
  on('turn.complete', async ($, e, next) => {
    const u = e.usage
    if (u) {
      const n = u.input_tokens + u.output_tokens + u.cache_read_input_tokens + u.cache_creation_input_tokens
      await update($, chat, c => c && { ...c, tokens: c.tokens + n })
    }
    return next(e)
  })

  on('session.measure', async ($, e, next) => {
    const usd = e.cost?.usd
    if (usd !== undefined) {
      const c = await read($, chat)
      if (!c) {
        try { await startChat($) } catch {}
      }
      await update($, chat, c => c && { ...c, cost: usd })
    }
    return next(e)
  })

  on('command.run', { command: 'scrooge' }, async ($, e) => {
    const [sub, ...rest] = e.args.trim().split(/\s+/).filter(Boolean)
    if (!sub) {
      const isHidden = await update($, hidden, h => !h)
      void refresh($)
      return { text: `Scrooge overlay ${isHidden ? 'hidden' : 'shown'} above the prompt. Commands: /scrooge <status|tools|providers|models|health|last|usage>, /scrooge-switch, /scrooge-tool, /scrooge-guard, /scrooge-key.` }
    }
    if (!PASSTHROUGH.has(sub)) return { text: `Unknown: ${sub}. Try: ${[...PASSTHROUGH].join(', ')}` }
    const r = await scrooge($, [sub, ...rest], sub === 'health' || sub === 'usage' ? 240_000 : 60_000)
    return { text: r.out || '(no output)' }
  })

  on('command.run', { command: 'scrooge-switch' }, async ($, e) => {
    const model = e.args.trim()
    if (!model) return { text: 'Usage: /scrooge-switch <provider/model>  (list: /scrooge models)' }
    return { text: await act($, ['switch', model], 600_000) }
  })

  on('command.run', { command: 'scrooge-tool' }, async ($, e) => {
    const [action, id, flag] = e.args.trim().split(/\s+/)
    if (!['enable', 'disable'].includes(action ?? '') || !id) return { text: 'Usage: /scrooge-tool enable|disable <id> [--global]' }
    return { text: await act($, ['tools', action!, id, ...(flag === '--global' ? ['--global'] : [])], 600_000) }
  })

  on('command.run', { command: 'scrooge-guard' }, async ($, e) => {
    const v = e.args.trim()
    if (v !== 'on' && v !== 'off') return { text: 'Usage: /scrooge-guard on|off' }
    return { text: await act($, ['set', 'guard', v]) }
  })

  on('command.run', { command: 'scrooge-key' }, async (_$, e) => {
    const provider = e.args.trim() || 'nvidia_nim'
    // A key typed into the chat would land in the transcript; the CLI reads it hidden instead.
    return { text: `Type this at the prompt (the key is read hidden, never sent to Claude):\n  ! scrooge key ${provider}` }
  })

  on('command.run', { command: 'scrooge-mode' }, async ($, e) => {
    const v = e.args.trim()
    if (v !== 'free' && v !== 'adaptive') return { text: 'Usage: /scrooge-mode free|adaptive' }
    return { text: await act($, ['set', 'mode', v]) }
  })

  // The overlay: Scrooge's band above the prompt. `/scrooge` hides or shows it.
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey || (await read($, hidden))) return next(e)
    const { Box, Text, Button } = $.ui.resolve(e)
    const st = await read($, status)
    const u = await read($, usage)
    const c = await read($, chat)
    const msg = await read($, message)
    const isBusy = await read($, busy)
    const now = await $.clock.now()

    if (!st) return <Text dimColor>🪙 Scrooge: {msg || 'loading `scrooge status`…'}</Text>

    const live = st.live
    const running = live?.state === 'running'
    const elapsed = running && live?.started ? Math.round(now / 1000 - live.started) : live?.seconds ?? 0
    const lastCmd = live?.commands?.[live.commands.length - 1]
    const [main, ...fallbacks] = st.coder.chain

    const claude = (k: Period | 'chat'): Spend | null | undefined => (k === 'chat' ? c : u?.[k])
    const free = (k: Period | 'chat'): Tally | undefined => st.periods[k]
    const freeTokens = (t?: Tally) => (t ? t.coder_tokens_in + t.coder_tokens_out : 0)
    // What the free coder's tokens would have cost at your own average Claude rate (all time).
    const rate = u && u.all.tokens ? u.all.cost / u.all.tokens : null
    const W = 16
    const row = (label: string, color: string, cells: string[], dim = false) => (
      <Box key={label} flexDirection="row">
        <Box width={14}>
          <Text bold color={color} dimColor={dim}>{label}</Text>
        </Box>
        {cells.map((t, i) => (
          <Box key={`${label}${i}`} width={W}>
            <Text color={dim ? undefined : color} dimColor={dim}>{t}</Text>
          </Box>
        ))}
      </Box>
    )

    const isPaid = live?.model?.startsWith('claude/')
    const label = isPaid ? (
      <Text>
        <Text bold color="yellow">● Sonnet working</Text>
        <Text dimColor> (paid, cheap)</Text>
      </Text>
    ) : (
      <Text bold color="green">● Free model working</Text>
    )
    const who = running ? (
      <Text>
        {label}{' '}
        {short(live?.model)} · {elapsed}s · {live?.steps ?? 0} steps
        {lastCmd ? ` · ${lastCmd[1] ? '✓' : '✗'} ${lastCmd[0].slice(0, 32)}` : ''}
        {(live?.rate_limited ?? []).length ? <Text color="yellow"> · rate-limited: {live!.rate_limited!.map(short).join(', ')}</Text> : ''}
      </Text>
    ) : e.props.isWorking ? (
      <Text>
        <Text bold color="magenta">● Claude working</Text>
        <Text dimColor> (paid) · free coder ready: {short(main)}</Text>
      </Text>
    ) : (
      <Text dimColor>
        ○ idle · free coder: {short(main)}
        {fallbacks.length ? ` +${fallbacks.length} fallback` : ''}
        {live?.state === 'done' ? ` · last task ${live.status} in ${elapsed}s` : ''}
      </Text>
    )

    return (
      <Box flexDirection="column">
        <Box flexDirection="row" justifyContent="space-between">
          <Box flexDirection="row" gap={1}>
            <Text bold color="yellow">🪙 Scrooge</Text>
            {who}
          </Box>
          <Box flexDirection="row" gap={1}>
            <Button key="refresh" label="↻" onPress={() => void (refresh($), refreshUsage($))} />
            <Button
              key="guard"
              label={st.project.guard ? 'Disable guard' : 'Enable guard'}
              onPress={() => void act($, ['set', 'guard', st.project.guard ? 'off' : 'on'])}
            />
            <Button key="hide" label="Hide" onPress={() => update($, hidden, () => true)} />
          </Box>
        </Box>
        {row('', 'white', COLUMNS.map(([, label]) => label), true)}
        {row('Claude spent', 'magenta', COLUMNS.map(([k]) => {
          const sp = claude(k)
          return sp ? `${kTokens(sp.tokens)} ~${usd(sp.cost)}` : '…'
        }))}
        {row('Free coder', 'cyan', COLUMNS.map(([k]) => `${kTokens(freeTokens(free(k)))} $0`))}
        {row('Saved', 'green', COLUMNS.map(([k]) => (rate === null ? '…' : `~${usd(freeTokens(free(k)) * rate)}`)))}
        <Text dimColor>
          {st.project.guard ? '🔒 guard on' : <Text color="red">🔓 GUARD OFF: Claude may edit code</Text>} · proxy {st.proxy.up ? 'up' : 'idle'} · {st.periods.today.runs} runs today
          {st.periods.today.rate_limited ? `, ${st.periods.today.rate_limited} rate-limited` : ''}
          {st.project.installed ? '' : ' · not installed here'} · $ = list-price estimate
          · mode {st.coder.mode === 'adaptive' ? `adaptive (${st.coder.paid_model})` : 'free'}
        </Text>
        {st.safety.map(p => (
          <Text key={p} color="red">⚠ {p}</Text>
        ))}
        {msg !== '' && <Text dimColor={!isBusy}>{msg.slice(0, 120)}</Text>}
      </Box>
    )
  })
}
