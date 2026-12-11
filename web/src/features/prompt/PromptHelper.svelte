<script lang="ts">
  import { api } from '$lib/api'
  import { segmentsToText, session } from '$lib/session.svelte'
  import type { LoraRef, PromptHelperMode } from '$lib/types'
  import { Button, IconButton, InfoTip, Popover, Segmented, Spinner, toast } from '$lib/ui'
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
        text="Rewrites the prompt into natural language Krea 2 understands through an ACP agent (Claude Code by default, Settings > Prompt helper). Extend grows an idea or tags into a full scene, Perfect polishes what is there. Composes for the current width and height. Locked boilerplate and LoRA triggers are kept. The agent gets no tools or permissions."
      />
    </div>
    <TextInput bind:value={instruction} placeholder="Extra request, e.g. make it night" disabled={running} onenter={run} />
    {#if running || text || error}
      <div class="out" class:err={!!error} aria-live="polite">
        {#if error}{error}{:else if result}{result}{:else if text}{text}{:else}<span class="status"><Spinner size={14} />{status}</span>{/if}
      </div>
    {/if}
    <div class="acts">
      {#if running}
        <Button size="sm" icon="stop" onclick={stop}>Stop</Button>
      {:else if result}
        <Button size="sm" icon="refresh" onclick={run}>Retry</Button>
        <Button size="sm" variant="primary" icon="check" onclick={apply}>Apply</Button>
      {:else}
        <Button size="sm" variant="primary" icon="auto_fix_high" onclick={run}>Rewrite</Button>
      {/if}
    </div>
  </div>
</Popover>

<style>
  :global(.phelper) {
    width: min(400px, calc(100vw - 24px));
  }
  .body {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-3);
  }
  .row {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
  }
  .out {
    max-height: 260px;
    overflow: auto;
    white-space: pre-wrap;
    font-size: var(--fs-sm);
    line-height: 1.5;
    color: var(--text);
    background: var(--grad-1);
    border-radius: var(--r-sm);
    padding: var(--sp-2) var(--sp-3);
  }
  .out.err {
    color: var(--danger);
  }
  .status {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    color: var(--text-muted);
  }
  .acts {
    display: flex;
    justify-content: flex-end;
    gap: var(--sp-2);
  }
</style>
