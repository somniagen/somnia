import { toast } from '$lib/ui'
import type { Download, DownloadErrorCode } from '$lib/types'
import { fmtSize } from './util'

export const isActive = (d: Download) => d.status === 'queued' || d.status === 'downloading'
// still on the list: running, paused or failed (resumable)
export const isOpen = (d: Download) => isActive(d) || d.status === 'paused' || d.status === 'error'

export function fmtEta(s: number | null | undefined) {
  if (s == null || !isFinite(s)) return ''
  if (s < 60) return `${Math.max(1, Math.round(s))}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${String(Math.round(s % 60)).padStart(2, '0')}s`
  return `${Math.floor(s / 3600)}h ${String(Math.round((s % 3600) / 60)).padStart(2, '0')}m`
}

export function fmtSpeed(b: number) {
  return b > 0 ? `${fmtSize(b)}/s` : ''
}

export const pct = (d: Download) => (d.total ? Math.min(100, Math.round((d.received / d.total) * 100)) : 0)

const TOKEN: Partial<Record<DownloadErrorCode, string>> = {
  civitai_token: 'Add token',
  civitai_denied: 'Check token',
  hf_token: 'Add token',
  hf_gated: 'Check token',
}

// a settings link that fixes the error, when there is one
export function errorFix(code: string | null | undefined): { label: string; href: string } | null {
  if (!code) return null
  const t = TOKEN[code as DownloadErrorCode]
  if (t) return { label: t, href: '#/settings/sources' }
  if (code === 'disk') return { label: 'Storage', href: '#/settings/storage' }
  return null
}

export const tokenKind = (code: string | null | undefined) =>
  code === 'civitai_token' || code === 'civitai_denied' ? 'Civitai' : code === 'hf_token' || code === 'hf_gated' ? 'Hugging Face' : null

// toast for a download that could not start (token, disk space, already there)
export function downloadFailed(e: unknown) {
  const err = e as { message?: string; code?: string }
  const fix = errorFix(err?.code)
  toast.error('Download failed', {
    description: err?.message,
    action: fix ? { label: fix.label, run: () => (location.hash = fix.href) } : undefined,
  })
}
