export type Command = [string, boolean]

export type Live = {
  state: 'running' | 'done'
  task: string
  model: string | null
  started?: number
  finished?: number
  steps?: number
  commands?: Command[]
  status?: string
  seconds?: number
  rate_limited?: string[]
  coder_tokens?: { input: number; output: number }
}

export type Tool = {
  id: string
  name: string
  kind: string
  enabled: boolean
  project: boolean
  global: boolean
  missing: string[]
}

export type Provider = {
  id: string
  name: string
  allowed: boolean
  key: boolean
  key_optional: boolean
  limits: string
}

export type Status = {
  version: string
  project: { root: string | null; installed: boolean; guard: boolean }
  coder: { chain: string[]; max_turns: number }
  proxy: { url: string; up: boolean }
  safety: string[]
  providers: Provider[]
  tools: Tool[]
  live: Live | null
  today: {
    runs: number
    ok: number
    rate_limited: number
    coder_tokens_in: number
    coder_tokens_out: number
  }
}

export type Usage = { tokens: number; output: number; cost: number; date: string }

declare module 'claude-code' {
  interface PluginState {
    'scrooge-mctoken': {
      status: Shaped<Status | null>
      usage: Shaped<Usage | null>
      message: string
      busy: boolean
      hidden: boolean
    }
  }
}
