import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Live, Status, Usage } from '../types'

const PANE = 'scrooge'
const TITLE = 'Scrooge McToken'
// Bump a shape tag when that value's fields change: it declines what an older version stored.
const status = atom({ plugin: 'scrooge-mctoken', key: 'status' } as const, null, { shape: 'status-1' })
const usage = atom({ plugin: 'scrooge-mctoken', key: 'usage' } as const, null, { shape: 'usage-1' })
const message = atom({ plugin: 'scrooge-mctoken', key: 'message' } as const, '')
const busy = atom({ plugin: 'scrooge-mctoken', key: 'busy' } as const, false)

type $T = EngineInterface

const ANSI = /\x1b\[[0-9;]*m/g
const clean = (s: string) => s.replace(ANSI, '').trim()
const kTokens = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : `${n}`)
const short = (model: string | null | undefined) => (model ?? '-').split('/').slice(1).join('/') || '-'

const COMMANDS: Record<string, string> = {
  scrooge: 'Scrooge McToken: open the live panel. Args: status | tools | providers | models [provider] | health | last | usage',
  'scrooge-switch': 'Change the free coder model (tested first): /scrooge-switch <provider/model>',
  'scrooge-tool': 'Toggle a toolkit tool: /scrooge-tool enable|disable <id> [--global]',
  'scrooge-guard': "Turn the architect's source-edit guard on or off: /scrooge-guard on|off",
  'scrooge-key': 'How to add a provider API key without pasting it in the chat',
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
  const r = await scrooge($, ['status', '--json'], 20_000)
  if (r.code !== 0) {
    await update($, message, () => r.out.split('\n').slice(-1)[0] ?? 'status failed')
    return
  }
  try {
    const data = JSON.parse(r.out) as Status
    await update($, status, () => data)
  } catch {
    await update($, message, () => 'could not read `scrooge status --json`')
  }
}

async function refreshUsage($: $T): Promise<void> {
  const r = await scrooge($, ['usage', 'daily', '--json'], 180_000)
  if (r.code !== 0) return
  try {
    const days = (JSON.parse(r.out).daily ?? []) as Array<Record<string, number | string>>
    const today = days[days.length - 1]
    if (!today) return
    const u: Usage = {
      date: String(today.period ?? ''),
      tokens: Number(today.totalTokens ?? 0),
      output: Number(today.outputTokens ?? 0),
      cost: Number(today.totalCost ?? 0),
    }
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
    void refresh($)
    void refreshUsage($)
    $.clock.every(2_000, () => void poll($))
    $.clock.every(30_000, () => void refresh($))
    $.clock.every(300_000, () => void refreshUsage($))
    return started
  })

  on('command.run', { command: 'scrooge' }, async ($, e) => {
    const [sub, ...rest] = e.args.trim().split(/\s+/).filter(Boolean)
    if (!sub) {
      await $.ui.open({ id: PANE, title: TITLE })
      void refresh($)
      return { text: 'Scrooge panel opened. Commands: /scrooge <status|tools|providers|models|health|last|usage>, /scrooge-switch, /scrooge-tool, /scrooge-guard, /scrooge-key.' }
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

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const st = await read($, status)
    const u = await read($, usage)
    const msg = await read($, message)
    const isBusy = await read($, busy)
    const now = await $.clock.now()

    if (!st) {
      return (
        <Box flexDirection="column">
          <Text dimColor>Loading `scrooge status`…</Text>
          {msg !== '' && <Text color="red">{msg}</Text>}
        </Box>
      )
    }
    const live = st.live
    const running = live?.state === 'running'
    const elapsed = running && live?.started ? Math.round(now / 1000 - live.started) : live?.seconds ?? 0
    const t = st.today
    const inProject = st.project.installed

    return (
      <Box flexDirection="column" gap={1}>
        <Box flexDirection="column">
          <Text bold>🪙 Coder {st.proxy.up ? '' : '(proxy down: starts on demand)'}</Text>
          <Text>{st.coder.chain.map(short).join(' → ')}</Text>
          <Text dimColor>
            edit guard {st.project.guard ? 'on' : 'off'} · {inProject ? 'project installed' : 'not installed here'}
          </Text>
          {st.safety.map(p => (
            <Text color="red">⚠ {p}</Text>
          ))}
        </Box>

        <Box flexDirection="column">
          <Text bold>{running ? '⏳ Delegation running' : 'Last delegation'}</Text>
          {!live && <Text dimColor>None yet in this project.</Text>}
          {live && (
            <Text>
              {running ? 'running' : live.status} · {short(live.model)} · {elapsed}s
              {running ? ` · ${live.steps ?? 0} steps` : ''}
              {live.coder_tokens ? ` · ${kTokens(live.coder_tokens.input)} in / ${kTokens(live.coder_tokens.output)} out` : ''}
            </Text>
          )}
          {(live?.commands ?? []).slice(-5).map(([cmd, passed]) => (
            <Text color={passed ? 'green' : 'red'}>
              {passed ? '✓' : '✗'} {cmd.slice(0, 60)}
            </Text>
          ))}
          {(live?.rate_limited ?? []).length > 0 && (
            <Text color="yellow">rate-limited: {live!.rate_limited!.map(short).join(', ')}</Text>
          )}
        </Box>

        <Box flexDirection="column">
          <Text bold>Tokens today</Text>
          <Text>
            Claude (you pay): {u ? `${kTokens(u.tokens)} · ${kTokens(u.output)} out · ~$${u.cost.toFixed(2)} list` : '…'}
          </Text>
          <Text>
            Free coder: {kTokens(t.coder_tokens_in)} in / {kTokens(t.coder_tokens_out)} out · $0
          </Text>
          <Text dimColor>
            {t.runs} runs · {t.ok} OK · {t.rate_limited} rate-limit hits (24h)
          </Text>
        </Box>

        <Box flexDirection="column">
          <Text bold>Providers</Text>
          {st.providers
            .filter(p => p.allowed)
            .map(p => (
              <Text>
                {p.key || p.key_optional ? '●' : '○'} {p.id}: {p.key ? 'key' : p.key_optional ? 'anonymous' : 'no key'} ·{' '}
                <Text dimColor>{p.limits.split('.')[0]}</Text>
              </Text>
            ))}
        </Box>

        <Box flexDirection="column">
          <Text bold>Toolkit</Text>
          {st.tools.map(tool => (
            <Box flexDirection="row" gap={1}>
              <Text color={tool.project || tool.global ? 'green' : undefined} dimColor={!tool.enabled}>
                {tool.project || tool.global ? '●' : '○'} {tool.id}
                {tool.global ? ' (global)' : ''}
                {tool.missing.length ? ` missing ${tool.missing.join(',')}` : ''}
              </Text>
              {inProject && (
                <Button
                  key={`t-${tool.id}`}
                  label={tool.enabled ? 'off' : 'on'}
                  onPress={() => void act($, ['tools', tool.enabled ? 'disable' : 'enable', tool.id], 600_000)}
                />
              )}
            </Box>
          ))}
        </Box>

        <Box flexDirection="row" gap={1}>
          <Button key="refresh" label="Refresh" onPress={() => void (refresh($), refreshUsage($))} />
          <Button
            key="guard"
            label={st.project.guard ? 'Guard off' : 'Guard on'}
            onPress={() => void act($, ['set', 'guard', st.project.guard ? 'off' : 'on'])}
          />
        </Box>
        {msg !== '' && <Text dimColor={!isBusy}>{msg.slice(0, 120)}</Text>}
      </Box>
    )
  })
}
