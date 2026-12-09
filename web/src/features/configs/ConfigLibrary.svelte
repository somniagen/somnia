<script lang="ts">
  import { models } from '$features/models/store.svelte'
  import { Button, Checkbox, EmptyState, IconButton, Menu, SearchField, Skeleton, toast, type MenuItem } from '$lib/ui'
  import { session } from '$lib/session.svelte'
  import type { SavedConfig } from '$lib/types'
  import { applyConfig, configs, deleteConfig, refreshConfigs, renameConfig, restoreConfig, saveConfig, updateConfig } from './configs.svelte'

  let { onload }: { onload?: (c: SavedConfig) => void } = $props()

  let q = $state('')
  let name = $state('')
  let withPrompt = $state(true)
  let saving = $state(false)
  let editing = $state<string | null>(null)
  let editName = $state('')

  $effect(() => models.start())
  $effect(() => {
    if (!configs.loaded && !configs.loading) refreshConfigs().catch(() => toast.error('Could not load configs'))
  })

  const shown = $derived.by(() => {
    const s = q.trim().toLowerCase()
    return configs.items.filter((c) => !s || c.name.toLowerCase().includes(s) || (c.params.model ?? '').toLowerCase().includes(s))
  })

  const fail = (t: string) => (e: unknown) => toast.error(t, { description: e instanceof Error ? e.message : undefined })

  async function save() {
    if (saving) return
    saving = true
    try {
      await saveConfig(name || `Config ${configs.items.length + 1}`, withPrompt)
      name = ''
      toast.success('Config saved')
    } catch (e) {
      fail('Could not save')(e)
    } finally {
      saving = false
    }
  }

  function load(c: SavedConfig) {
    applyConfig(c)
    onload?.(c)
  }

  async function commitRename(c: SavedConfig) {
    if (editing !== c.id) return
    const n = editName.trim()
    editing = null
    if (n && n !== c.name) await renameConfig(c, n).catch(fail('Rename failed'))
  }
  async function remove(c: SavedConfig) {
    try {
      await deleteConfig(c)
      toast('Config deleted', { description: c.name, action: { label: 'Undo', run: () => restoreConfig(c) } })
    } catch (e) {
      fail('Delete failed')(e)
    }
  }

  function items(c: SavedConfig): MenuItem[] {
    return [
      { label: 'Load', icon: 'input', onselect: () => load(c) },
      { label: 'Overwrite with current', icon: 'save', onselect: () => updateConfig(c).then(() => toast.success('Config updated')).catch(fail('Could not save')) },
      {
        label: 'Rename',
        icon: 'edit',
        onselect: () => {
          editing = c.id
          editName = c.name
        },
      },
      { separator: true },
      { label: 'Delete', icon: 'delete', danger: true, onselect: () => remove(c) },
    ]
  }

  // model, size, sampler and the passes that are on, in one line
  function summary(c: SavedConfig) {
    const p = c.params
    const m = p.model ? (models.get(p.model)?.name ?? p.model.replace(/^checkpoint:/, '').replace(/\.\w+$/, '')) : ''
    const on = [p.secondPass?.enabled && 'hires', p.detailers?.some((d) => d.enabled) && 'detailer', p.upscale?.enabled && 'upscale', p.loras?.length && `${p.loras.length} lora`].filter(Boolean)
    return [m, p.width && `${p.width}x${p.height}`, p.sampler, p.steps && `${p.steps} steps`, p.cfg != null && `cfg ${p.cfg}`, ...on].filter(Boolean).join('  ')
  }
  const missingModel = (c: SavedConfig) => models.loaded && !!c.params.model && !models.get(c.params.model)

  function focusEl(n: HTMLInputElement) {
    n.focus()
    n.select()
  }
</script>

<div class="lib">
  <form
    class="row"
    onsubmit={(e) => {
      e.preventDefault()
      save()
    }}
  >
    <input class="inp" bind:value={name} placeholder="Name" aria-label="Config name" />
    <Button size="sm" variant="primary" icon="bookmark_add" type="submit" loading={saving} disabled={!session.params}>Save</Button>
  </form>
  <Checkbox bind:checked={withPrompt} label="Include prompt" />
  {#if configs.items.length > 4}
    <SearchField size="sm" class="search" aria-label="Search configs" bind:value={q} />
  {/if}

  <div class="list">
    {#if !configs.loaded && configs.loading}
      {#each [0, 1, 2] as i (i)}<Skeleton height="44px" radius="var(--r-md)" />{/each}
    {:else if !configs.items.length}
      <EmptyState compact icon="tune" title="No saved configs" />
    {:else if !shown.length}
      <EmptyState compact icon="search_off" title="No matches" />
    {:else}
      {#each shown as c (c.id)}
        <div class="item">
          {#if editing === c.id}
            <input
              class="inp grow"
              bind:value={editName}
              aria-label="New name"
              use:focusEl
              onkeydown={(e) => {
                if (e.key === 'Enter') commitRename(c)
                else if (e.key === 'Escape') {
                  e.stopPropagation()
                  editing = null
                }
              }}
              onblur={() => commitRename(c)}
            />
          {:else}
            <button type="button" class="main" onclick={() => load(c)}>
              <span class="nm">
                {c.name}
                {#if c.family !== session.family}<span class="tag">{c.family}</span>{/if}
                {#if c.withPrompt}<span class="icon pi" aria-label="Includes prompt">notes</span>{/if}
                {#if missingModel(c)}<span class="icon warn" title="Checkpoint not installed">warning</span>{/if}
              </span>
              <span class="pv">{summary(c)}</span>
            </button>
            <Menu items={items(c)} placement="bottom-end" label="Config actions">
              {#snippet trigger({ toggle, open })}
                <IconButton icon="more_horiz" label="More" size="sm" active={open} onclick={toggle} />
              {/snippet}
            </Menu>
          {/if}
        </div>
      {/each}
    {/if}
  </div>
</div>

<style>
  .lib {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    min-width: 0;
  }
  .row {
    display: flex;
    gap: var(--sp-2);
  }
  .inp {
    flex: 1;
    min-width: 0;
    height: var(--control-h-sm);
    padding: 0 8px;
    border: 0;
    border-radius: var(--r-sm);
    background: var(--surface-2);
    color: var(--text);
    font: inherit;
    font-size: var(--fs-sm);
    outline: none;
  }
  .inp:focus-visible {
    box-shadow: inset 0 0 0 1px var(--focus-line);
    background: var(--surface-3);
  }
  .inp::placeholder {
    color: var(--text-faint);
  }
  .list {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .item {
    display: flex;
    align-items: center;
    gap: 2px;
    border-radius: var(--r-md);
    transition: background var(--dur-fast) var(--ease);
  }
  .item:hover {
    background: var(--hover);
  }
  .grow {
    margin: 4px;
  }
  .main {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 1px;
    padding: 6px 8px;
    border: 0;
    border-radius: var(--r-md);
    background: none;
    color: var(--text);
    font: inherit;
    text-align: left;
    cursor: pointer;
  }
  .main:active {
    background: var(--pressed);
  }
  .nm,
  .pv {
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .nm {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: var(--fs-sm);
  }
  .tag {
    color: var(--text-faint);
    font-size: var(--fs-xs);
  }
  .pi,
  .warn {
    font-size: 14px;
    color: var(--text-faint);
  }
  .warn {
    color: var(--warning);
  }
  .pv {
    color: var(--text-faint);
    font-size: var(--fs-xs);
    white-space: pre;
  }
  @media (pointer: coarse) {
    .inp,
    .lib :global(.search) {
      height: var(--control-h);
    }
    .main {
      padding: 9px 8px;
    }
  }
</style>
