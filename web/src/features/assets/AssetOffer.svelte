<script lang="ts">
  import { Button, Sheet } from '$lib/ui'
  import AssetList from './AssetList.svelte'
  import { assets } from './store.svelte'

  // global "needs a download" sheet, opened by assets.offer() when something is blocked
  $effect(() => assets.start())

  const items = $derived(assets.offerIds.map((id) => assets.get(id)).filter((a) => !!a))
  const done = $derived(items.length > 0 && items.every((a) => a.status === 'installed'))
</script>

<Sheet bind:open={assets.offerOpen} title={done ? 'Ready' : 'Needs a download'} width={560} snaps={[0.7]}>
  <div class="offer">
    {#if assets.offerReason && !done}<p class="why">{assets.offerReason}</p>{/if}
    <AssetList {items} showSkipped />
  </div>
  {#snippet footer()}
    <Button onclick={() => (assets.offerOpen = false)}>{done ? 'Done' : 'Not now'}</Button>
  {/snippet}
</Sheet>

<style>
  .offer {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }
  .why {
    margin: 0;
    color: var(--text-muted);
    font-size: var(--fs-sm);
  }
  .why::first-letter {
    text-transform: uppercase;
  }
</style>
