<script lang="ts">
  import { api } from '$lib/api'
  import { segmentsToText, session } from '$lib/session.svelte'
  import type { LoraRef, PromptHelperMode } from '$lib/types'
  import { Button, IconButton, InfoTip, Popover, Segmented, Spinner, toast, tooltip } from '$lib/ui'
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

  $effect(() => {
    if (open) loadLoras()
  })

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
    status = 'Starting agent'
    try {
      await api.promptHelper(
        { mode, prompt: free, instruction: instruction.trim(), keep, context: fixed, width: session.params?.width, height: session.params?.height },
        (e) => {
          if (e.type === 'status') status = e.text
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
  .words {
    font-size: var(--fs-xs);
    color: var(--text-faint);
    font-variant-numeric: tabular-nums;
  }
</style>
