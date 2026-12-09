<script lang="ts">
  import { BottomSheet, Button, IconButton, Menu, Modal, SearchField, Segmented, Slider, EmptyState, mobile, toast, type MenuItem, type SliderZone } from '$lib/ui'
  import { api } from '$lib/api'
  import { session } from '$lib/session.svelte'
  import type { CivitaiModel, Family, LoraRef, LocalModel } from '$lib/types'
  import CivitaiDetail from './CivitaiDetail.svelte'
  import { modelDefaults } from './defaults.svelte'
  import { models } from './store.svelte'

  let { family, loras = $bindable([]) }: { family: Family; loras: LoraRef[] } = $props()

  $effect(() => models.start())
  $effect(() => modelDefaults.start())

  let open = $state(false)
  let q = $state('')
  let view = $state<'recent' | 'all'>('recent')
  const off = $state<Record<string, number>>({})
  let detail = $state<CivitaiModel | null>(null)
  let detailVersion = $state<number | null>(null)
  let detailOpen = $state(false)

  const byId = $derived(new Map(models.list.map((m) => [m.id, m])))
  const used = $derived(new Set(loras.map((l) => l.id)))
  const compatible = $derived(models.list.filter((m) => m.kind === 'lora' && (!m.family || m.family === family)))
  const available = $derived.by(() => {
    const recent = models.recent()
    const s = q.trim().toLowerCase()
    const hit = (m: LocalModel) =>
      !s ||
      m.name.toLowerCase().includes(s) ||
      m.civitai?.name.toLowerCase().includes(s) ||
      m.civitai?.trainedWords.some((w) => w.toLowerCase().includes(s))
    const list = compatible.filter(hit)
    const rank = (id: string) => {
      const r = recent.indexOf(id)
      return r < 0 ? 999 : r
    }
    if (view === 'recent' && !s) {
      const rec = list.filter((m) => rank(m.id) < 999).sort((a, b) => rank(a.id) - rank(b.id))
      if (rec.length) return rec
    }
    return list.sort((a, b) => a.name.localeCompare(b.name))
  })

  function add(m: LocalModel) {
    if (used.has(m.id)) {
      remove(m.id)
      return
    }
    loras = [...loras, { id: m.id, weight: modelDefaults.weight(m.id) }]
    models.touch(m.id)
  }
  function remove(id: string) {
    loras = loras.filter((l) => l.id !== id)
  }
  function setWeight(id: string, w: number) {
    loras = loras.map((l) => (l.id === id ? { ...l, weight: w } : l))
  }
  function toggle(l: LoraRef) {
    if (l.weight !== 0) {
      off[l.id] = l.weight
      setWeight(l.id, 0)
    } else {
      setWeight(l.id, off[l.id] ?? modelDefaults.weight(l.id))
    }
  }
  async function showDetail(m: LocalModel) {
    const c = m.civitai
    if (!c?.modelId) return
    try {
      detail = await api.civitaiModel(c.modelId)
      detailVersion = c.versionId
      detailOpen = true
    } catch (e) {
      toast.error('Civitai unreachable', { description: e instanceof Error ? e.message : undefined })
    }
  }
  function addTriggers(m: LocalModel) {
    for (const w of m.civitai?.trainedWords ?? []) session.addBoilerplate(w.trim().replace(/,+$/, ''), 'positive', 'copper')
    toast.success('Trigger words added')
  }
  function menu(l: LoraRef): MenuItem[] {
    const d = modelDefaults.map[l.id]?.weight
    const m = byId.get(l.id)
    return [
      { label: 'Examples and prompts', icon: 'photo_library', disabled: !m?.civitai?.modelId, onselect: () => m && showDetail(m) },
      { label: 'Add trigger words', icon: 'lock_add', disabled: !m?.civitai?.trainedWords.length, onselect: () => m && addTriggers(m) },
      { separator: true },
      { label: 'Save weight as default', icon: 'bookmark_add', disabled: l.weight === 0 || l.weight === d, onselect: () => modelDefaults.saveWeight(l.id, l.weight) },
      { label: d === undefined ? 'Reset weight' : `Reset to ${d}`, icon: 'restart_alt', disabled: l.weight === (d ?? 1), onselect: () => setWeight(l.id, d ?? 1) },
      { label: 'Clear default weight', icon: 'bookmark_remove', danger: true, disabled: d === undefined, onselect: () => modelDefaults.clear(l.id) },
    ]
  }
  const nameOf = (id: string) => byId.get(id)?.name ?? id.replace(/^lora:/, '')
  const missing = (id: string) => models.loaded && !byId.has(id)
  // below 0 the lora pushes away from what it learned, far above 1 it usually overcooks
  const WEIGHT_ZONES: SliderZone[] = [
    { to: -0.01, tone: 'danger', hint: 'Inverted' },
    { from: 1.55, tone: 'warn', hint: 'Overcooks' },
  ]
</script>

{#snippet picker()}
  <div class="ptop">
    <!-- svelte-ignore a11y_autofocus -->
    <SearchField class="lp-search" bind:value={q} autofocus={!mobile.current} placeholder="Name or trigger word" />
    {#if !q}
      <Segmented size="sm" items={[{ value: 'recent', label: 'Recent' }, { value: 'all', label: `All ${compatible.length}` }]} bind:value={view} />
    {/if}
  </div>
  <div class="pgrid">
    {#each available as m (m.id)}
      {@const on = used.has(m.id)}
      <button type="button" class="pcard" class:on onclick={() => add(m)} aria-pressed={on}>
        <div class="pimg">
          {#if m.previewUrl}<img src={m.previewUrl} alt="" loading="lazy" />{:else}<span class="icon">deployed_code</span>{/if}
          <span class="pick icon">{on ? 'check' : 'add'}</span>
          {#if modelDefaults.map[m.id]?.weight !== undefined}<span class="pw">{modelDefaults.map[m.id].weight}</span>{/if}
        </div>
        <span class="pn" title={m.civitai?.name ?? m.name}>{m.civitai?.name ?? m.name}</span>
        {#if m.civitai?.trainedWords.length}<span class="sub">{m.civitai.trainedWords.join(', ')}</span>{/if}
      </button>
    {:else}
      <EmptyState compact icon="deployed_code" title={q ? 'No matches' : 'No loras'} />
    {/each}
  </div>
{/snippet}

<div class="lp">
  {#each loras as l (l.id)}
    {@const m = byId.get(l.id)}
    <div class="item" class:off={l.weight === 0}>
      <button type="button" class="thumb" title={m?.civitai?.modelId ? 'Examples and prompts' : undefined} disabled={!m?.civitai?.modelId} onclick={() => m && showDetail(m)}>
        {#if m?.previewUrl}<img src={m.previewUrl} alt="" loading="lazy" />{:else}<span class="icon">{missing(l.id) ? 'error' : 'deployed_code'}</span>{/if}
      </button>
      <div class="body">
        <div class="head">
          <span class="nm" class:bad={missing(l.id)} title={missing(l.id) ? 'Not installed' : (m?.civitai?.name ?? nameOf(l.id))}>{nameOf(l.id)}</span>
          <IconButton
            icon={l.weight === 0 ? 'visibility_off' : 'visibility'}
            label={l.weight === 0 ? 'Enable' : 'Disable'}
            size="sm"
            variant="ghost"
            onclick={() => toggle(l)}
          />
          <Menu items={menu(l)} placement="bottom-end" label="LoRA actions">
            {#snippet trigger({ toggle, open })}
              <IconButton icon="more_horiz" label="More" size="sm" variant="ghost" active={open} onclick={toggle} />
            {/snippet}
          </Menu>
          <IconButton icon="close" label="Remove" size="sm" variant="ghost" onclick={() => remove(l.id)} />
        </div>
        <Slider value={l.weight} min={-2} max={2} step={0.05} origin={0} detents={[1]} zones={WEIGHT_ZONES} defaultValue={modelDefaults.weight(l.id)} editable oninput={(v: number) => setWeight(l.id, v)} />
      </div>
    </div>
  {/each}
  <Button icon="add" size="sm" onclick={() => (open = true)}>LoRA</Button>
</div>

{#if mobile.current}
  <BottomSheet bind:open title="LoRA" snaps={[0.7, 0.95]}>{@render picker()}</BottomSheet>
{:else}
  <Modal bind:open title="LoRA" width={720}>{@render picker()}</Modal>
{/if}

<CivitaiDetail model={detail} initialVersion={detailVersion} bind:open={detailOpen} />

<style>
  :global(.lp-search) {
    margin-bottom: var(--sp-2);
  }
  .lp {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--sp-2);
  }
  .item {
    display: flex;
    gap: var(--sp-3);
    width: 100%;
    padding: var(--sp-2);
    border: 1px solid var(--hairline);
    border-radius: var(--r-md);
    background: var(--surface-1);
  }
  .item.off .body {
    opacity: 0.5;
  }
  .body {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .head {
    display: flex;
    align-items: center;
    gap: 2px;
  }
  .nm {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: var(--fs-sm);
  }
  .thumb {
    width: 48px;
    height: 48px;
    flex: none;
    display: grid;
    place-items: center;
    border-radius: var(--r-sm);
    background: var(--surface-3);
    color: var(--text-faint);
    overflow: hidden;
  }
  .thumb img {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .ptop {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    margin-bottom: var(--sp-2);
  }
  .ptop :global(.lp-search) {
    flex: 1;
    margin: 0;
  }
  .pgrid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 120px), 1fr));
    gap: var(--sp-2);
    max-height: 62vh;
    overflow-y: auto;
    padding: 2px;
  }
  .pcard {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
    padding: 0 0 var(--sp-2);
    border: 1px solid var(--hairline);
    border-radius: var(--r-md);
    background: var(--surface-1);
    color: var(--text);
    font: inherit;
    text-align: left;
    overflow: hidden;
    cursor: pointer;
  }
  .pcard:hover {
    background: var(--hover);
  }
  .pcard:active {
    transform: scale(0.98);
  }
  .pcard.on {
    box-shadow: 0 0 0 1px var(--text);
  }
  .pimg {
    position: relative;
    display: grid;
    place-items: center;
    aspect-ratio: 3 / 4;
    background: var(--surface-3);
    color: var(--text-faint);
    overflow: hidden;
  }
  .pimg img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .pick {
    position: absolute;
    top: 6px;
    right: 6px;
    display: grid;
    place-items: center;
    width: 24px;
    height: 24px;
    border-radius: var(--r-sm);
    background: var(--scrim);
    color: var(--text);
    font-size: 18px;
  }
  .pcard.on .pick {
    background: var(--grad-accent);
    color: var(--text-on-accent);
  }
  .pw {
    position: absolute;
    left: 6px;
    bottom: 6px;
    padding: 0 5px;
    border-radius: var(--r-sm);
    background: var(--scrim);
    font-size: var(--fs-xs);
  }
  .pn,
  .sub {
    padding: 0 var(--sp-2);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .pn {
    margin-top: 4px;
    font-size: var(--fs-sm);
  }
  .sub {
    font-size: var(--fs-xs);
    color: var(--text-faint);
  }
  .nm.bad {
    color: var(--danger);
  }
  button.thumb {
    padding: 0;
    border: 0;
    cursor: pointer;
  }
  button.thumb:disabled {
    cursor: default;
  }
</style>
