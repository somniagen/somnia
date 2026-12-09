import { api } from '$lib/api'
import { session } from '$lib/session.svelte'
import type { GenParams, PromptSegment, SavedConfig } from '$lib/types'
import { toast } from '$lib/ui'

export const configs = $state<{ items: SavedConfig[]; loaded: boolean; loading: boolean }>({ items: [], loaded: false, loading: false })

// per run and per image fields that do not belong to a reusable setup
const DROP = ['prompt', 'negative', 'segments', 'init', 'stackId', 'runtime'] as const

const clean = (segs: PromptSegment[] | undefined) =>
  (segs ?? []).map((s) => ({ ...s, text: s.text })).filter((s) => s.locked || s.text.trim())

export async function refreshConfigs() {
  configs.loading = true
  try {
    configs.items = await api.configs()
    configs.loaded = true
  } finally {
    configs.loading = false
  }
}

export async function saveConfig(name: string, withPrompt: boolean) {
  const p = $state.snapshot(session.params) as GenParams | null
  if (!p) return
  const params: Partial<GenParams> = { ...p }
  for (const k of DROP) delete params[k]
  const f = session.family
  const c = await api.createConfig({
    name: name.trim() || 'Untitled',
    family: f,
    params,
    withPrompt,
    positive: withPrompt ? clean($state.snapshot(session.positive[f])) : null,
    negative: withPrompt ? clean($state.snapshot(session.negative[f])) : null,
  })
  configs.items = [c, ...configs.items]
  return c
}

// overwrites a saved config with the current setup, keeping its name and prompt choice
export async function updateConfig(c: SavedConfig) {
  const p = $state.snapshot(session.params) as GenParams | null
  if (!p) return
  const params: Partial<GenParams> = { ...p }
  for (const k of DROP) delete params[k]
  const f = session.family
  const u = await api.updateConfig({
    ...$state.snapshot(c),
    family: f,
    params,
    positive: c.withPrompt ? clean($state.snapshot(session.positive[f])) : null,
    negative: c.withPrompt ? clean($state.snapshot(session.negative[f])) : null,
  })
  configs.items = configs.items.map((x) => (x.id === u.id ? u : x))
}

export async function renameConfig(c: SavedConfig, name: string) {
  const u = await api.updateConfig({ ...$state.snapshot(c), name })
  configs.items = configs.items.map((x) => (x.id === u.id ? u : x))
}

export async function deleteConfig(c: SavedConfig) {
  await api.deleteConfig(c.id)
  configs.items = configs.items.filter((x) => x.id !== c.id)
}

export async function restoreConfig(c: SavedConfig) {
  const { id: _, createdAt: _c, updatedAt: _u, ...rest } = $state.snapshot(c)
  const n = await api.createConfig(rest)
  configs.items = [n, ...configs.items]
}

// replaces the whole setup of the config's family; the prompt stays unless the config saved one
export function applyConfig(c: SavedConfig) {
  const undo = session.applyParamsWithUndo({ ...$state.snapshot(c.params), family: c.family })
  if (c.withPrompt && c.positive) {
    session.positive[c.family] = $state.snapshot(c.positive)
    session.negative[c.family] = $state.snapshot(c.negative ?? [])
  }
  toast.success('Config loaded', { description: c.name, action: { label: 'Undo', run: undo } })
}
