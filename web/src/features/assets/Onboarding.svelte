<script lang="ts">
  import { Button, Card } from '$lib/ui'
  import AssetList from './AssetList.svelte'
  import { assets } from './store.svelte'

  // first run card: base models plus the recommended extras, nothing starts without a click
  $effect(() => assets.start())

  const first = $derived(!!assets.report?.firstRun)
  // later on only blocking items come back here, recommended ones live in the library
  const items = $derived(first ? assets.suggested : assets.required)
  const busy = $derived(items.some((a) => a.status === 'downloading'))
</script>

{#if items.length}
  <Card title={first ? 'Get started' : 'Missing downloads'} icon={first ? 'waving_hand' : 'download'} class="onb">
    {#snippet actions()}
      {#if !busy}<Button size="sm" variant="ghost" onclick={() => assets.skip(items.map((a) => a.id))}>Not now</Button>{/if}
    {/snippet}
    {#if first}<p class="lead">Pick a base model to download. Illustrious is the all rounder, Anima follows long prompts.</p>{/if}
    <AssetList {items} />
  </Card>
{/if}

<style>
  .lead {
    margin: 0 0 var(--sp-3);
    color: var(--text-muted);
    font-size: var(--fs-sm);
  }
</style>
