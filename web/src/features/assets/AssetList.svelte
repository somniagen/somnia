<script lang="ts">
  import { Button, IconButton, InfoTip, tooltip } from '$lib/ui'
  import { live } from '$lib/live.svelte'
  import type { Asset, AssetGroup, AssetTier } from '$lib/types'
  import DownloadControls from '$features/models/DownloadControls.svelte'
  import { fmtSize } from '$features/models/util'
  import { assets } from './store.svelte'

  interface Props {
    items: Asset[]
    // show the download all bar
    bulk?: boolean
    // skipped rows stay visible with an undo
    showSkipped?: boolean
    // tiers download all covers, all of them when unset
    tiers?: AssetTier[]
  }
  let { items, bulk = true, showSkipped = false, tiers }: Props = $props()

  const ICON: Record<AssetGroup, string> = {
    base: 'deployed_code',
    encoder: 'text_fields',
    preview: 'preview',
    detector: 'center_focus_weak',
    upscaler: 'zoom_out_map',
    bgremove: 'background_replace',
  }

  const rows = $derived(items.filter((a) => showSkipped || !a.skipped))
  const todo = $derived(rows.filter((a) => (a.status === 'missing' || a.status === 'error' || a.status === 'paused') && !a.skipped && (!tiers || tiers.includes(a.tier))))
  // bundled needs count once even when they are listed too
  const total = $derived.by(() => {
    const ids = new Set<string>()
    for (const a of todo) {
      ids.add(a.id)
      for (const n of a.needs) if (assets.get(n)?.status !== 'installed') ids.add(n)
    }
    return [...ids].reduce((s, id) => s + (assets.get(id)?.size ?? 0), 0)
  })
  const free = $derived(assets.report?.free ?? null)
  const tight = $derived(free !== null && total > free)

  const dls = (a: Asset) => a.downloads.map((id) => live.downloads[id]).filter((d) => d && d.status !== 'done' && d.status !== 'cancelled')
</script>

{#if bulk && todo.length > 1}
  <div class="bulk">
    <Button variant="primary" icon="download" loading={assets.busy} onclick={() => assets.approve(todo.map((a) => a.id))}>{tiers ? 'Download recommended' : 'Download all'}</Button>
    <span class="sum" class:tight>
      {fmtSize(total)}{#if free !== null}<span class="dim"> / {fmtSize(free)} free</span>{/if}
    </span>
    <InfoTip text="Nothing downloads until you approve it. Skipped items stay hidden here, the Models library still lists them." />
  </div>
{/if}

<ul class="list">
  {#each rows as a (a.id)}
    {@const active = dls(a)}
    <li class={['row', a.status, { skipped: a.skipped }]}>
      <span class="ic icon" aria-hidden="true">{ICON[a.group]}</span>
      <div class="meta">
        <div class="nm">
          <span class="t">{a.name}</span>
          {#if a.tier === 'required' && a.status !== 'installed'}<span class="need">Needed</span>{/if}
        </div>
        <div class="sub">
          <span>{fmtSize(a.size)}</span>
          {#if a.reason}<span>{a.reason}</span>{/if}
          {#if a.needs.length && a.status !== 'installed'}
            <span use:tooltip={'Also gets ' + a.needs.map((n) => assets.get(n)?.name ?? n).join(', ')}>+{a.needs.length}</span>
          {/if}
          <InfoTip placement="top">
            <div class="lic">
              <div>{a.license}</div>
              <a href={a.page} target="_blank" rel="noopener noreferrer">{new URL(a.page).host}</a>
            </div>
          </InfoTip>
        </div>
        {#if a.tokenMissing && a.status !== 'installed'}
          <a class="warn" href="#/settings/sources"><span class="icon">key</span>Civitai token needed</a>
        {/if}
      </div>
      <div class="act">
        {#if a.status === 'installed'}
          <span class="ok" aria-label="Installed" use:tooltip={'Installed'}><span class="icon">check</span></span>
        {:else if active.length}
          <div class="dl">
            {#each active as d (d.id)}<DownloadControls {d} compact />{/each}
          </div>
        {:else if a.skipped}
          <Button size="sm" variant="ghost" icon="undo" onclick={() => assets.skip([a.id], false)}>Skipped</Button>
        {:else}
          <IconButton icon="visibility_off" label="Skip" size="sm" onclick={() => assets.skip([a.id])} />
          <Button size="sm" variant="primary" icon="download" disabled={assets.busy} onclick={() => assets.approve([a.id])}>Get</Button>
        {/if}
      </div>
    </li>
  {/each}
</ul>

<style>
  .bulk {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sp-3);
    margin-bottom: var(--sp-3);
  }
  .sum {
    font-size: var(--fs-sm);
    font-variant-numeric: tabular-nums;
  }
  .sum.tight {
    color: var(--danger);
  }
  .dim {
    color: var(--text-faint);
  }
  .list {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .row {
    display: flex;
    align-items: center;
    gap: var(--sp-3);
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    background: var(--grad-2);
    box-shadow: var(--sheen);
    min-height: 52px;
  }
  .row.skipped .meta,
  .row.skipped .ic {
    opacity: 0.5;
  }
  .ic {
    color: var(--text-muted);
    font-size: 20px;
  }
  .row.installed .ic {
    color: var(--text-faint);
  }
  .meta {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .nm {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-width: 0;
    font-size: var(--fs-sm);
  }
  .t {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .need {
    flex-shrink: 0;
    padding: 0 6px;
    border-radius: var(--r-sm);
    background: var(--warning-soft);
    color: var(--warning);
    font-size: var(--fs-xs);
    line-height: 18px;
  }
  .sub {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 2px var(--sp-2);
    color: var(--text-faint);
    font-size: var(--fs-xs);
  }
  .lic {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .lic a {
    color: var(--text);
  }
  .warn {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    width: fit-content;
    color: var(--warning);
    font-size: var(--fs-xs);
    text-decoration: none;
  }
  .warn .icon {
    font-size: 14px;
  }
  .warn:hover {
    text-decoration: underline;
  }
  .act {
    display: flex;
    align-items: center;
    gap: var(--sp-1);
    flex-shrink: 0;
  }
  .dl {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    width: min(320px, 46vw);
  }
  .ok {
    display: grid;
    place-items: center;
    width: 28px;
    color: var(--success);
  }
  @media (max-width: 640px) {
    .row {
      flex-wrap: wrap;
    }
    .act:has(.dl) {
      flex-basis: 100%;
    }
    .dl {
      width: 100%;
    }
  }
</style>
