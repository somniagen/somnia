import { ApiError, api } from '$lib/api'
import { live } from '$lib/live.svelte'
import type { Asset, AssetReport } from '$lib/types'
import { toast } from '$lib/ui'
import { errorFix } from '$features/models/dl'

const missing = (a: Asset) => a.status !== 'installed'

class Assets {
  report = $state<AssetReport | null>(null)
  // the "needs a download" sheet
  offerOpen = $state(false)
  offerIds = $state<string[]>([])
  offerReason = $state<string | null>(null)
  busy = $state(false)
  private started = false

  get items() {
    return this.report?.items ?? []
  }

  // what first run and the onboarding card offer: blocking and recommended, not skipped
  get suggested() {
    return this.items.filter((a) => missing(a) && !a.skipped && (a.tier === 'required' || a.tier === 'recommended'))
  }

  get required() {
    return this.items.filter((a) => missing(a) && !a.skipped && a.tier === 'required')
  }

  start() {
    if (this.started) return
    this.started = true
    live.on((m) => {
      if (m.type === 'assets') {
        const { type, ...r } = m
        this.report = r
      } else if (m.type === 'snapshot') void this.refresh()
      else if (m.type === 'error' && m.assets?.length) this.offer(m.assets, m.message)
    })
    void this.refresh()
  }

  async refresh() {
    try {
      this.report = await api.assets()
    } catch {}
  }

  get(id: string) {
    return this.items.find((a) => a.id === id)
  }

  // the asset that would provide a model id, e.g. the default face detector
  forModel(modelId: string | null | undefined) {
    return modelId ? this.items.find((a) => a.modelId === modelId) : undefined
  }

  // opens the sheet for assets a feature needs; skipped ones are shown again since something asked for them
  offer(ids: string[], reason?: string) {
    const all = new Set(ids)
    for (const id of ids) for (const n of this.get(id)?.needs ?? []) all.add(n)
    const want = [...all].filter((id) => {
      const a = this.get(id)
      return !a || missing(a)
    })
    if (!want.length) return false
    this.offerIds = want
    this.offerReason = reason ?? null
    this.offerOpen = true
    return true
  }

  // true when the error was a missing asset and the sheet took over
  handle(e: unknown) {
    if (e instanceof ApiError && e.code === 'missing_assets' && e.assets?.length) return this.offer(e.assets, e.message)
    return false
  }

  async approve(ids: string[]) {
    if (!ids.length) return
    this.busy = true
    try {
      const r = await api.assetDownload(ids)
      for (const err of r.errors) {
        const fix = errorFix(err.code)
        toast.error(this.get(err.id)?.name ?? err.id, {
          description: err.message,
          action: fix ? { label: fix.label, run: () => (location.hash = fix.href) } : undefined,
        })
      }
      if (r.downloads.length) toast.info(r.downloads.length > 1 ? `${r.downloads.length} downloads started` : 'Download started')
      await this.refresh()
    } catch (e) {
      toast.error('Download failed', { description: e instanceof Error ? e.message : undefined })
    } finally {
      this.busy = false
    }
  }

  async skip(ids: string[], skipped = true) {
    try {
      this.report = await api.assetSkip(ids, skipped)
    } catch (e) {
      toast.error('Could not save', { description: e instanceof Error ? e.message : undefined })
    }
  }
}

export const assets = new Assets()
