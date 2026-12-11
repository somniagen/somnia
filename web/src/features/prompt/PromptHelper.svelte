<script lang="ts">
  import { api } from '$lib/api'
  import { segmentsToText, session } from '$lib/session.svelte'
  import type { HelperStyle, LoraRef, PromptHelperMode } from '$lib/types'
  import { Button, IconButton, InfoTip, Menu, Popover, Segmented, Spinner, toast, tooltip, type MenuItem } from '$lib/ui'
  import TextInput from '$features/shell/TextInput.svelte'
  import { loadLoras, loraModels } from './tags.svelte'

  let { loras = [] }: { loras?: LoraRef[] } = $props()

  let open = $state(false)
  let btn = $state<HTMLButtonElement>()
  let mode = $state<PromptHelperMode>('extend')
  let instruction = $state('')
  let text = $state('')
  let status = $state('')
  let error = $state('')
  let result = $state<string | null>(null)
  let running = $state(false)
  let ctrl: AbortController | null = null

  // style steering: '' none, 'random' any style per request, else a HelperStyle id
  const STYLE_KEY = 'somnia.helperStyle'
  let styles = $state<HelperStyle[]>([])
  let styleId = $state(localStorage.getItem(STYLE_KEY) ?? '')
  let usedStyle = $state('')
  let editing = $state<{ id: string | null; name: string; text: string } | null>(null)

  $effect(() => {
    if (open) {
      loadLoras()
      loadStyles()
    }
  })
  $effect(() => {
    localStorage.setItem(STYLE_KEY, styleId)
  })

  async function loadStyles() {
    try {
      styles = await api.helperStyles()
      if (styleId && styleId !== 'random' && !styles.some((s) => s.id === styleId)) styleId = ''
    } catch {
      // the picker just stays empty
    }
  }

  const current = $derived(styles.find((s) => s.id === styleId))
  const styleLabel = $derived(styleId === 'random' ? 'Random style' : (current?.name ?? 'No style'))
  const styleItems = $derived.by(() => {
    const items: MenuItem[] = [
      { label: 'No style', checked: !styleId, onselect: () => (styleId = '') },
      { label: 'Random', icon: 'casino', checked: styleId === 'random', disabled: !styles.length, onselect: () => (styleId = 'random') },
      { separator: true },
      ...styles.map((s) => ({ label: s.name, checked: s.id === styleId, onselect: () => (styleId = s.id) })),
      { separator: true },
    ]
    const c = current
    if (c && !c.builtin) items.push({ label: 'Edit style', icon: 'edit', onselect: () => (editing = { id: c.id, name: c.name, text: c.text }) })
    else if (c) items.push({ label: 'Duplicate style', icon: 'content_copy', onselect: () => (editing = { id: null, name: `${c.name} copy`, text: c.text }) })
    items.push({ label: 'New style', icon: 'add', onselect: () => (editing = { id: null, name: '', text: '' }) })
    return items
  })

  async function saveStyle() {
    if (!editing || !editing.text.trim()) return
    const body = { name: editing.name.trim() || 'My style', text: editing.text.trim() }
    try {
      const s = editing.id ? await api.updateHelperStyle({ id: editing.id, ...body }) : await api.createHelperStyle(body)
      await loadStyles()
      styleId = s.id
      editing = null
    } catch (e) {
      toast.error('Style not saved', { description: (e as Error).message })
    }
  }

  async function deleteStyle() {
    if (!editing?.id) return
    const gone = styles.find((s) => s.id === editing!.id)
    try {
      await api.deleteHelperStyle(editing.id)
      if (styleId === editing.id) styleId = ''
      editing = null
      await loadStyles()
      if (gone)
        toast.success('Style deleted', {
          action: {
            label: 'Undo',
            run: async () => {
              const s = await api.createHelperStyle({ name: gone.name, text: gone.text })
              await loadStyles()
              styleId = s.id
            },
          },
        })
    } catch (e) {
      toast.error('Not deleted', { description: (e as Error).message })
    }
  }

  const segs = $derived(session.positive[session.family] ?? [])
  const free = $derived(segmentsToText(segs.filter((s) => !s.locked)))
  const fixed = $derived(segmentsToText(segs.filter((s) => s.locked)))
  const keep = $derived.by(() => {
    const out = new Set<string>()
    for (const l of loras) for (const w of loraModels.list.find((m) => m.id === l.id)?.civitai?.trainedWords ?? []) if (w.trim()) out.add(w.trim())
    return [...out]
  })

  // the frame the agent composes for, shown so the result is no surprise
  const RATIOS: [number, number][] = [[1, 1], [5, 4], [4, 3], [3, 2], [16, 9], [2, 1], [21, 9]]
  const frame = $derived.by(() => {
    const w = session.params?.width ?? 0
    const h = session.params?.height ?? 0
    if (!w || !h) return null
    const r = Math.max(w, h) / Math.min(w, h)
    const [a, b] = RATIOS.reduce((best, q) => (Math.abs(q[0] / q[1] - r) < Math.abs(best[0] / best[1] - r) ? q : best))
    if (Math.abs(r - 1) < 0.06) return { icon: 'crop_square', label: '1:1', size: `${w}x${h}` }
    return h > w ? { icon: 'crop_portrait', label: `${b}:${a}`, size: `${w}x${h}` } : { icon: 'crop_landscape', label: `${a}:${b}`, size: `${w}x${h}` }
  })
  const shown = $derived(result ?? text)
  const words = $derived(shown.trim() ? shown.trim().split(/\s+/).length : 0)

  async function copy() {
    if (!result) return
    await navigator.clipboard.writeText(result)
    toast.success('Copied')
  }

  async function run() {
    ctrl?.abort()
    ctrl = new AbortController()
    running = true
    text = ''
    error = ''
    result = null
    usedStyle = ''
    status = 'Starting agent'
    try {
      await api.promptHelper(
        { mode, prompt: free, instruction: instruction.trim(), keep, context: fixed, width: session.params?.width, height: session.params?.height, style: styleId || undefined },
        (e) => {
          if (e.type === 'style') usedStyle = e.name
          else if (e.type === 'status') status = e.text
          else if (e.type === 'text') text += e.text
          else if (e.type === 'done') result = e.prompt
          else error = e.message
        },
        ctrl.signal,
      )
      if (!result && !error) error = 'No answer from the agent'
    } catch (e) {
      if ((e as Error).name !== 'AbortError') error = (e as Error).message
    } finally {
      running = false
      ctrl = null
    }
  }

  function stop() {
    ctrl?.abort()
  }

  function apply() {
    if (!result) return
    session.setPrompt(result)
    open = false
    toast.success('Prompt rewritten', { action: { label: 'Undo', run: () => session.undo() } })
  }
</script>

<IconButton bind:el={btn} icon="auto_fix_high" label="Prompt helper" size="sm" active={open} onclick={() => (open = !open)} />

<Popover bind:open anchor={btn} placement="bottom-end" class="phelper">
  {#if editing}
    <div class="body">
      <TextInput class="req" bind:value={editing.name} placeholder="Style name" />
      <TextInput
        class="req styletext"
        multiline
        rows={9}
        bind:value={editing.text}
        placeholder="How the caption should look, e.g. a cinematic anime still: open with one sentence naming it, describe film lighting, end with the technique"
      />
      <div class="acts">
        {#if editing.id}<Button size="sm" variant="danger" icon="delete" onclick={deleteStyle}>Delete</Button>{/if}
        <span class="grow"></span>
        <Button size="sm" onclick={() => (editing = null)}>Cancel</Button>
        <Button size="sm" variant="primary" icon="check" disabled={!editing.text.trim()} onclick={saveStyle}>Save</Button>
      </div>
    </div>
  {:else}
  <div class="body">
    <div class="row">
      <Segmented
        size="sm"
        items={[
          { value: 'extend', label: 'Extend', icon: 'unfold_more' },
          { value: 'perfect', label: 'Perfect', icon: 'auto_fix_high' },
        ]}
        bind:value={mode}
        disabled={running}
      />
      <InfoTip
        text="Rewrites the prompt into the long caption style Krea 2 likes through an ACP agent (Claude Code by default, Settings > Prompt helper). Extend grows an idea or tags into a full scene, Perfect reorders and tightens what is there. Composes for the current size. Locked boilerplate and LoRA triggers are kept. The agent gets no tools or permissions."
      />
      <span class="grow"></span>
      {#if frame}
        <span class="frame" use:tooltip={`Composes for ${frame.size}`}><span class="icon" aria-hidden="true">{frame.icon}</span>{frame.label}</span>
      {/if}
    </div>
    <div class="row">
      <Menu items={styleItems} placement="bottom-start" label="Style">
        {#snippet trigger({ toggle, open: o })}
          <Button size="sm" variant="ghost" icon={styleId === 'random' ? 'casino' : 'palette'} iconRight="expand_more" class={['stylebtn', { set: !!styleId }]} disabled={running} onclick={toggle} aria-expanded={o}>
            {styleLabel}
          </Button>
        {/snippet}
      </Menu>
      <InfoTip text={'Steers the look of the caption: built in styles or your own. Random picks one each time you rewrite. In a style, {a|b|c} picks one option per rewrite.'} />
      {#if usedStyle && styleId === 'random'}<span class="used">{usedStyle}</span>{/if}
    </div>
    <TextInput class="req" bind:value={instruction} placeholder="Extra request, e.g. make it night" disabled={running} onenter={run} />
    {#if running || shown || error}
      <div class="out" class:err={!!error} class:live={running} aria-live="polite">
        {#if error}<span class="icon" aria-hidden="true">error</span>{error}{:else if shown}{shown}{:else}<span class="status"><Spinner size={14} />{status}</span>{/if}
      </div>
    {/if}
    <div class="acts">
      {#if words && !error}<span class="words">{words} words</span>{/if}
      <span class="grow"></span>
      {#if running}
        <Button size="sm" icon="stop" onclick={stop}>Stop</Button>
      {:else if result}
        <IconButton icon="content_copy" label="Copy" size="sm" onclick={copy} />
        <Button size="sm" icon="refresh" onclick={run}>Retry</Button>
        <Button size="sm" variant="primary" icon="check" onclick={apply}>Apply</Button>
      {:else}
        <Button size="sm" variant="primary" icon="auto_fix_high" onclick={run}>{error ? 'Try again' : 'Rewrite'}</Button>
      {/if}
    </div>
  </div>
  {/if}
</Popover>

<style>
  :global(.phelper) {
    width: min(420px, calc(100vw - 24px));
  }
  .body {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-3);
  }
  .row,
  .acts {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
  }
  .grow {
    flex: 1;
  }
  .frame {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: var(--fs-xs);
    line-height: 16px;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }
  .frame .icon {
    display: block;
    font-size: 16px;
    line-height: 1;
  }
  .body :global(.req) {
    background: var(--grad-1);
  }
  .body :global(.req:hover),
  .body :global(.req:focus) {
    background: var(--grad-2);
  }
  .out {
    max-height: 280px;
    overflow: auto;
    white-space: pre-wrap;
    font-size: var(--fs-sm);
    line-height: 1.55;
    color: var(--text);
    background: var(--grad-1);
    border-radius: var(--r-md);
    padding: var(--sp-2) var(--sp-3);
  }
  .out.live::after {
    content: '';
    display: inline-block;
    width: 2px;
    height: 1em;
    margin-left: 2px;
    vertical-align: text-bottom;
    background: var(--text-muted);
    animation: caret 1s steps(2) infinite;
  }
  @keyframes caret {
    50% {
      opacity: 0;
    }
  }
  .out.err {
    display: flex;
    gap: var(--sp-2);
    color: var(--danger);
    white-space: normal;
  }
  .out.err .icon {
    font-size: 18px;
  }
  .status {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    color: var(--text-muted);
  }
  .body :global(.styletext) {
    padding: var(--sp-2) var(--sp-3);
    line-height: 1.5;
    resize: vertical;
  }
  .row :global(.stylebtn) {
    color: var(--text-muted);
  }
  .row :global(.stylebtn.set) {
    color: var(--text);
  }
  .used {
    font-size: var(--fs-xs);
    color: var(--text-faint);
  }
  .words {
    font-size: var(--fs-xs);
    color: var(--text-faint);
    font-variant-numeric: tabular-nums;
  }
</style>
