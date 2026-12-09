<script lang="ts">
  import { InfoTip } from '$lib/ui'
  import { live } from '$lib/live.svelte'
  import DownloadControls from './DownloadControls.svelte'
  import { fmtEta, fmtSpeed, isActive, isOpen } from './dl'
  import { fmtSize } from './util'

  const open = $derived(Object.values(live.downloads).filter(isOpen))
  const running = $derived(open.filter(isActive))
  const speed = $derived(running.reduce((s, d) => s + d.speed, 0))
  const left = $derived(running.reduce((s, d) => s + Math.max(0, d.total - d.received), 0))
  // overall eta assumes the current combined rate holds
  const eta = $derived(speed > 0 ? left / speed : null)
</script>

{#if open.length}
  <section class="strip" aria-label="Downloads">
    {#if open.length > 1}
      <div class="head">
        <span class="icon">download</span>
        <span>{running.length ? `${running.length} downloading` : `${open.length} paused`}</span>
        {#if speed > 0}<span class="dim">{fmtSpeed(speed)}</span>{/if}
        {#if eta}<span class="dim">{fmtEta(eta)} left</span>{/if}
        {#if left}<span class="dim">{fmtSize(left)} to go</span>{/if}
        <InfoTip text="Two files download at a time. Paused and failed downloads keep their partial file and resume where they stopped, even after a restart." />
      </div>
    {/if}
    {#each open as d (d.id)}
      <DownloadControls {d} />
    {/each}
  </section>
{/if}

<style>
  .strip {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-3);
    border: 1px solid var(--hairline);
    border-radius: var(--r-md);
    background: var(--grad-1);
    box-shadow: var(--sheen);
  }
  .head {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sp-2);
    font-size: var(--fs-sm);
  }
  .head .icon {
    color: var(--text-muted);
    font-size: 18px;
  }
  .dim {
    color: var(--text-faint);
    font-size: var(--fs-xs);
    font-variant-numeric: tabular-nums;
  }
</style>
