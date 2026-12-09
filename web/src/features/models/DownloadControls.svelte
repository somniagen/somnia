<script lang="ts">
  import { IconButton, ProgressBar, toast } from '$lib/ui'
  import { api } from '$lib/api'
  import type { Download } from '$lib/types'
  import { errorFix, fmtEta, fmtSpeed, pct } from './dl'
  import { fmtSize } from './util'

  // progress, rate, eta and pause / resume / retry / cancel for one download
  interface Props {
    d: Download
    // single line, no name (file rows in detail sheets)
    compact?: boolean
  }
  let { d, compact = false }: Props = $props()

  const fix = $derived(d.status === 'error' ? errorFix(d.errorCode) : null)
  const gated = $derived(d.status === 'error' && d.errorCode === 'hf_gated' && d.repo ? `https://huggingface.co/${d.repo}` : null)
  const value = $derived(d.status === 'queued' && !d.received ? null : d.total ? d.received / d.total : null)
  const bar = $derived(d.status === 'error' ? 'error' : d.status === 'downloading' || d.status === 'queued' ? 'running' : 'idle')

  async function run(fn: () => Promise<unknown>) {
    try {
      await fn()
    } catch (e) {
      toast.error(d.name, { description: e instanceof Error ? e.message : undefined })
    }
  }
</script>

<div class={['dc', d.status, { compact }]}>
  <div class="row">
    {#if !compact}<span class="nm" title={d.name}>{d.name}</span>{/if}
    <span class="st" aria-live="polite">
      {#if d.status === 'error'}
        <span class="err" title={d.error ?? ''}>{d.error ?? 'Failed'}</span>
      {:else if d.status === 'queued'}
        Queued
      {:else if d.status === 'paused'}
        Paused <span class="dim">{pct(d)}%</span>
      {:else}
        <span class="num">{pct(d)}%</span>
        {#if !compact && d.total}<span class="dim">{fmtSize(d.received)} / {fmtSize(d.total)}</span>{/if}
        {#if d.speed > 0}<span class="dim num">{fmtSpeed(d.speed)}</span>{/if}
        {#if d.eta}<span class="dim num">{fmtEta(d.eta)}</span>{/if}
      {/if}
    </span>
    {#if fix}<a class="fix" href={fix.href}>{fix.label}</a>{/if}
    {#if gated}<a class="fix" href={gated} target="_blank" rel="noopener noreferrer">Accept license</a>{/if}
    <span class="btns">
      {#if d.status === 'downloading' || d.status === 'queued'}
        <IconButton icon="pause" label="Pause" size="sm" onclick={() => run(() => api.pauseDownload(d.id))} />
      {:else if d.status === 'paused'}
        <IconButton icon="play_arrow" label="Resume" size="sm" onclick={() => run(() => api.resumeDownload(d.id))} />
      {:else if d.status === 'error'}
        <IconButton icon="refresh" label="Retry" size="sm" onclick={() => run(() => api.resumeDownload(d.id))} />
      {/if}
      <IconButton icon="close" label="Cancel" size="sm" variant="danger" onclick={() => run(() => api.cancelDownload(d.id))} />
    </span>
  </div>
  <ProgressBar {value} status={bar} height={3} />
</div>

<style>
  .dc {
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-width: 0;
  }
  .row {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-width: 0;
    font-size: var(--fs-sm);
  }
  .nm {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .st {
    display: flex;
    gap: var(--sp-2);
    align-items: baseline;
    min-width: 0;
    color: var(--text-muted);
    font-size: var(--fs-xs);
    white-space: nowrap;
  }
  .compact .st {
    flex: 1;
  }
  .num {
    font-variant-numeric: tabular-nums;
  }
  .dim {
    color: var(--text-faint);
  }
  .err {
    color: var(--danger);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
    max-width: 36ch;
  }
  .compact .err {
    max-width: none;
  }
  .fix {
    flex-shrink: 0;
    color: var(--text);
    font-size: var(--fs-xs);
    font-weight: 500;
    text-decoration: underline;
    text-underline-offset: 2px;
    text-decoration-color: var(--text-faint);
  }
  .fix:hover {
    text-decoration-color: var(--text);
  }
  .btns {
    display: flex;
    flex-shrink: 0;
  }
  @media (max-width: 640px) {
    .row {
      flex-wrap: wrap;
    }
    .nm {
      flex-basis: 100%;
    }
    .st {
      flex: 1;
    }
  }
</style>
