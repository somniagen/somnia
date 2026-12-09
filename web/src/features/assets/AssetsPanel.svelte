<script lang="ts">
  import type { AssetGroup } from '$lib/types'
  import AssetList from './AssetList.svelte'
  import { assets } from './store.svelte'

  // every manifest entry, grouped, in the models library
  let { open = $bindable(false) }: { open?: boolean } = $props()

  $effect(() => assets.start())

  const GROUPS: { value: AssetGroup; label: string }[] = [
    { value: 'base', label: 'Base models' },
    { value: 'encoder', label: 'Encoders and VAEs' },
    { value: 'preview', label: 'Live previews' },
    { value: 'detector', label: 'Detectors' },
    { value: 'upscaler', label: 'Upscalers' },
    { value: 'bgremove', label: 'Background removal' },
  ]
  const missing = $derived(assets.items.filter((a) => a.status !== 'installed' && !a.skipped && a.tier !== 'optional').length)
</script>

<section class="ap">
  <button type="button" class="hd" aria-expanded={open} onclick={() => (open = !open)}>
    <span class="icon">inventory_2</span>
    <span class="t">Recommended</span>
    {#if missing}<span class="n">{missing} missing</span>{:else if assets.report}<span class="ok icon">check</span>{/if}
    <span class="grow"></span>
    <span class="icon chev" class:open>expand_more</span>
  </button>
  {#if open}
    <div class="body">
      {#if missing || assets.items.some((a) => a.status !== 'installed' && a.tier !== 'optional')}
        <AssetList items={assets.items.filter((a) => a.status !== 'installed' && a.tier !== 'optional')} tiers={['required', 'recommended']} showSkipped />
      {/if}
      {#each GROUPS as g (g.value)}
        {@const items = assets.items.filter((a) => a.group === g.value && (a.status === 'installed' || a.tier === 'optional'))}
        {#if items.length}
          <div class="g">
            <div class="gl">{g.label}</div>
            <AssetList {items} bulk={false} showSkipped />
          </div>
        {/if}
      {/each}
    </div>
  {/if}
</section>

<style>
  .ap {
    border: 1px solid var(--hairline);
    border-radius: var(--r-md);
    background: var(--grad-1);
    box-shadow: var(--sheen);
  }
  .hd {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    width: 100%;
    min-height: 44px;
    padding: 0 var(--sp-3);
    border: 0;
    background: none;
    color: var(--text);
    font: inherit;
    font-size: var(--fs-sm);
    cursor: pointer;
    border-radius: var(--r-md);
  }
  .hd:hover {
    background: var(--hover);
  }
  .hd:active {
    background: var(--pressed);
  }
  .hd .icon {
    color: var(--text-muted);
    font-size: 20px;
  }
  .n {
    color: var(--warning);
    font-size: var(--fs-xs);
  }
  .hd .ok {
    color: var(--success);
    font-size: 18px;
  }
  .grow {
    flex: 1;
  }
  .chev {
    transition: transform var(--dur) var(--ease);
  }
  .chev.open {
    transform: rotate(180deg);
  }
  .body {
    display: flex;
    flex-direction: column;
    gap: var(--sp-4);
    padding: 0 var(--sp-3) var(--sp-3);
  }
  .gl {
    margin-bottom: var(--sp-2);
    color: var(--text-muted);
    font-size: var(--fs-sm);
  }
</style>
