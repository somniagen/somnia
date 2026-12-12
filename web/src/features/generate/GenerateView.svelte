<script lang="ts">
  import { keepScroll } from '$lib/restore'
  import { MediaQuery } from 'svelte/reactivity'
  import Lightbox from '$features/gallery/Lightbox.svelte'
  import QueuePanel from '$features/queue/QueuePanel.svelte'
  import Recent from '$features/queue/Recent.svelte'
  import { boot } from '$features/shell/boot.svelte'
  import { api } from '$lib/api'
  import { live } from '$lib/live.svelte'
  import { session } from '$lib/session.svelte'
  import type { GalleryItem } from '$lib/types'
  import { Button, EmptyState, IconButton, Kbd, Menu, ProgressBar, Sheet, Skeleton, mobile, reducedMotion, toast, type MenuItem } from '$lib/ui'
  import { eta, statusText } from '$features/shell/status'
  import Onboarding from '$features/assets/Onboarding.svelte'
  import { assets } from '$features/assets/store.svelte'
  import { addFile } from './actions.svelte'
  import ParamsPanel from './ParamsPanel.svelte'
  import Preview from './Preview.svelte'

  const wide = new MediaQuery('(min-width: 1240px)')

  let collapsed = $state(read('somnia.panel.collapsed') === '1')
  let queueOpen = $state(false)
  let shown = $state<GalleryItem | null>(null)
  let follow = $state(true)
  let busy = $state(false)
  let dragging = $state(false)
  let lightbox = $state<number | null>(null)
  let scroller = $state<HTMLDivElement>()
  let pv = $state(0)
  let raf = 0

  function read(k: string) {
    try {
      return localStorage.getItem(k)
    } catch {
      return null
    }
  }
  function toggleCollapsed() {
    collapsed = !collapsed
    try {
      localStorage.setItem('somnia.panel.collapsed', collapsed ? '1' : '0')
    } catch {}
  }

  const RANGE = 220

  function onscroll() {
    if (raf) return
    raf = requestAnimationFrame(() => {
      raf = 0
      pv = Math.min(1, Math.max(0, (scroller?.scrollTop ?? 0) / RANGE))
    })
  }
  // a focused text field collapses the preview so the keyboard leaves room for the prompt
  let typing = $state(false)
  let anim = $state(false)
  let animTimer: ReturnType<typeof setTimeout> | undefined
  const ep = $derived(typing ? 1 : pv)
  const textual = 'textarea, [contenteditable="true"], input:not([type="range"]):not([type="checkbox"]):not([type="radio"])'
  function setTyping(v: boolean) {
    if (v === typing) return
    typing = v
    anim = true
    clearTimeout(animTimer)
    animTimer = setTimeout(() => (anim = false), 320)
  }
  function focusin(e: FocusEvent) {
    if ((e.target as HTMLElement | null)?.closest(textual)) setTyping(true)
  }
  function focusout(e: FocusEvent) {
    if (!(e.relatedTarget as HTMLElement | null)?.closest?.(textual)) setTyping(false)
  }

  // decided on press, a tap that blurs the prompt expands the header before the click lands
  let hdrCompact = false
  function hdrDown() {
    hdrCompact = ep >= 0.4
  }
  function hdrClick(e: MouseEvent) {
    if (!hdrCompact) return
    hdrCompact = false
    e.stopPropagation()
    e.preventDefault()
    if (typing) {
      ;(document.activeElement as HTMLElement | null)?.blur()
      setTyping(false)
    }
    const el = scroller
    if (!el) return
    const from = el.scrollTop
    const t0 = performance.now()
    const D = reducedMotion.current ? 1 : 280
    const tick = (t: number) => {
      const k = Math.min(1, (t - t0) / D)
      el.scrollTop = from * (1 - (1 - (1 - k) ** 3))
      if (k < 1) requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
  }

  const latest = $derived(live.recent[0] ?? null)
  const active = $derived(live.queue.filter((j) => j.status === 'queued' || j.status === 'running').length)
  const running = $derived(!!live.running || !!live.current)
  const ready = $derived(boot.state === 'ready' && !!session.params)

  $effect(() => {
    const id = latest?.id
    if (id) shown = live.recent[0]
    else shown = null
  })
  $effect(() => {
    void live.current?.jobId
    follow = true
  })

  const repeating = $derived(live.queue.some((j) => j.repeat))
  const onb = $derived(assets.report?.firstRun ? assets.suggested.length > 0 : assets.required.length > 0)

  async function generate(count?: number, repeat = false) {
    if (busy || !ready) return
    if (!session.params?.model) {
      const base = assets.items.filter((a) => a.group === 'base').map((a) => a.id)
      if (assets.report?.firstRun && assets.offer(base, 'Somnia needs a base model to generate')) return
      return toast.error('Pick a model first')
    }
    busy = true
    if (mobile.current) navigator.vibrate?.(10)
    try {
      await session.generate(count, repeat)
      follow = true
      if (count && count > 1) toast.success(`Queued ${count}`)
    } catch (e) {
      if (!assets.handle(e)) toast.error('Could not queue', { description: e instanceof Error ? e.message : String(e) })
    } finally {
      busy = false
    }
  }
  async function stopRepeat() {
    try {
      await api.stopRepeat()
      toast.success('Stops after this one')
    } catch (e) {
      toast.error('Could not stop', { description: e instanceof Error ? e.message : String(e) })
    }
  }
  const bulk = $derived<MenuItem[]>([
    ...[4, 10, 25, 50].map((n) => ({ label: `Queue ${n}`, icon: 'playlist_add', onselect: () => generate(n) })),
    { separator: true },
    repeating
      ? { label: 'Stop repeating', icon: 'stop_circle', danger: true, onselect: stopRepeat }
      : { label: 'Until stopped', icon: 'all_inclusive', onselect: () => generate(1, true) },
  ])

  // the job id a cancel was sent for, the button reacts at once instead of waiting for the job to stop
  let stopping = $state<string | null>(null)
  async function cancel() {
    const j = live.running
    if (!j || stopping === j.id) return
    stopping = j.id
    try {
      await api.cancel(j.id)
    } catch (e) {
      stopping = null
      toast.error('Could not cancel', { description: e instanceof Error ? e.message : String(e) })
    }
  }
  function pick(it: GalleryItem) {
    shown = it
    follow = false
  }

  const idx = $derived(shown ? live.recent.findIndex((i) => i.id === shown!.id) : -1)
  const onLive = $derived(running && follow)
  const pos = $derived(!onLive && idx >= 0 && live.recent.length > 1 ? `${idx + 1}/${live.recent.length}` : undefined)
  function swipe(dir: 1 | -1) {
    const n = onLive ? (dir === 1 ? 0 : -1) : idx + dir
    if (n < 0) {
      if (!running || onLive) return
      follow = true
    } else if (n < live.recent.length) pick(live.recent[n])
    else return
    navigator.vibrate?.(8)
  }

  // the collapsed header shows the image as a thumbnail at the left edge, its status fills the rest
  const aspect = $derived.by(() => {
    const d = onLive ? live.running?.params : shown
    return d?.width && d?.height ? d.width / d.height : 1
  })
  const thumbW = $derived(Math.min(2, Math.max(0.5, aspect)) * 58)
  function removed() {
    shown = live.recent[0] ?? null
  }

  $effect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
        e.preventDefault()
        generate()
      }
      // text fields keep their own undo
      const k = e.key.toLowerCase()
      if (!(e.ctrlKey || e.metaKey) || e.altKey || (k !== 'z' && k !== 'y')) return
      if ((e.target as HTMLElement | null)?.closest('input, textarea, [contenteditable="true"]')) return
      e.preventDefault()
      if (k === 'y' || e.shiftKey) session.redo()
      else session.undo()
    }
    let depth = 0
    const hasFiles = (e: DragEvent) => !!e.dataTransfer?.types.includes('Files')
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return
      depth++
      dragging = true
    }
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return
      depth = Math.max(0, depth - 1)
      if (!depth) dragging = false
    }
    const over = (e: DragEvent) => {
      if (hasFiles(e)) e.preventDefault()
    }
    const drop = (e: DragEvent) => {
      if (!hasFiles(e)) return
      e.preventDefault()
      depth = 0
      dragging = false
      const f = Array.from(e.dataTransfer?.files ?? []).find((x) => x.type.startsWith('image/'))
      if (f) addFile(f)
    }
    const paste = (e: ClipboardEvent) => {
      if ((e.target as HTMLElement | null)?.closest('input, textarea, [contenteditable="true"]')) return
      const f = Array.from(e.clipboardData?.files ?? []).find((x) => x.type.startsWith('image/'))
      if (f) {
        e.preventDefault()
        addFile(f)
      }
    }
    addEventListener('keydown', key)
    addEventListener('dragenter', enter)
    addEventListener('dragleave', leave)
    addEventListener('dragover', over)
    addEventListener('drop', drop)
    addEventListener('paste', paste)
    return () => {
      removeEventListener('keydown', key)
      removeEventListener('dragenter', enter)
      removeEventListener('dragleave', leave)
      removeEventListener('dragover', over)
      removeEventListener('drop', drop)
      removeEventListener('paste', paste)
    }
  })
</script>

{#snippet genButtons()}
  <div class="gb">
    {#if running}
      <Button variant="danger" icon="stop" loading={stopping === live.running?.id} onclick={cancel} aria-label="Cancel current" class="stop">
        {stopping === live.running?.id ? 'Stopping' : 'Cancel'}
      </Button>
    {/if}
    <Button variant="primary" icon="auto_awesome" full loading={busy} disabled={!ready} onclick={() => generate()} class="go">
      Generate
      {#if active > 0}<span class="badge">{active}</span>{/if}
      {#if !mobile.current}<Kbd>Ctrl Enter</Kbd>{/if}
    </Button>
    {@render bulkMenu()}
  </div>
{/snippet}

{#snippet bulkMenu()}
  <Menu items={bulk} placement="top-end" label="Queue many">
    {#snippet trigger({ toggle, open })}
      <IconButton
        icon={repeating ? 'all_inclusive' : 'playlist_add'}
        label={repeating ? 'Repeating' : 'Queue many'}
        variant="default"
        class="bulk"
        active={open || repeating}
        disabled={!ready}
        onclick={toggle}
      />
    {/snippet}
  </Menu>
{/snippet}

{#snippet queueBody(recent: boolean)}
  <div class="qs">
    <QueuePanel title={!recent} />
    {#if recent && live.recent.length}
      <div class="rh">Recent</div>
      <Recent grid selectedId={shown?.id} onselect={(i) => (pick(i), (queueOpen = false))} />
    {/if}
  </div>
{/snippet}

{#snippet panel()}
  {#if boot.state === 'error'}
    <EmptyState icon="cloud_off" title="Could not load" description={boot.error}>
      <Button icon="refresh" onclick={() => boot.load()}>Retry</Button>
    </EmptyState>
  {:else if !ready}
    <div class="skel">
      <Skeleton height="34px" />
      <Skeleton height="34px" />
      <Skeleton height="120px" />
      <Skeleton height="80px" />
      <Skeleton height="34px" />
      <Skeleton height="34px" />
    </div>
  {:else}
    <ParamsPanel />
  {/if}
{/snippet}

{#if mobile.current}
  <div class="gen m">
    <div class="hdr" class:anim style="--p: {ep}; --tw: {thumbW}px" onpointerdowncapture={hdrDown} onclickcapture={hdrClick} role="presentation">
      <div class="pv">
        <Preview
          item={shown}
          live={follow}
          pos={idx > 0 ? pos : undefined}
          onswipe={swipe}
          onopen={() => (lightbox = Math.max(0, idx))}
          onbacktolive={() => (follow = true)}
        />
        <div class="cinfo" aria-hidden={ep < 0.5}>
          {#if onLive}
            <div class="crow">
              <span class="ctxt">{statusText(live.current)}</span>
              {#if live.current && live.current.phase !== 'load'}<span class="mono">{Math.round(live.current.overall * 100)}%</span>{/if}
            </div>
            <ProgressBar value={live.current?.overall ?? 0} status="running" label="Generating" />
            <div class="crow dim">
              <span>{active > 1 ? `${active - 1} queued` : ''}</span>
              <span class="mono">{eta(live.current?.etaSec)}</span>
            </div>
          {:else if shown}
            <div class="crow"><span class="ctxt mono">{shown.width}x{shown.height}</span>{#if pos}<span class="mono dim">{pos}</span>{/if}</div>
            <div class="crow dim"><span class="mono">{shown.seed}</span></div>
          {/if}
        </div>
        <button type="button" class="qbtn" onclick={() => (queueOpen = true)} aria-label="Queue">
          <span class="icon">queue</span>
          {#if active}<span class="qn">{active}</span>{/if}
        </button>
      </div>
    </div>
    <div class="mscroll" bind:this={scroller} use:keepScroll={'generate'} {onscroll} onfocusin={focusin} onfocusout={focusout}>
      {#if onb}<div class="onbm"><Onboarding /></div>{/if}
      {@render panel()}
    </div>
    <div class="mfoot">{@render genButtons()}</div>
  </div>
{:else}
  <div class="gen">
    <aside class="panel" class:collapsed>
      <div class="scroll" use:keepScroll={'params'}>{@render panel()}</div>
      <div class="foot">{@render genButtons()}</div>
    </aside>
    <section class="main">
      <div class="tools">
        <IconButton
          icon={collapsed ? 'left_panel_open' : 'left_panel_close'}
          label={collapsed ? 'Show parameters' : 'Hide parameters'}
          variant="default"
          onclick={toggleCollapsed}
        />
        {#if collapsed}
          <Button variant="primary" icon="auto_awesome" loading={busy} disabled={!ready} onclick={() => generate()}>
            Generate{#if active > 0}<span class="badge">{active}</span>{/if}
          </Button>
          {@render bulkMenu()}
        {/if}
        <span class="grow"></span>
        {#if !wide.current}
          <button type="button" class="qbtn d" onclick={() => (queueOpen = true)} aria-label="Queue">
            <span class="icon">queue</span>
            {#if active}<span class="qn">{active}</span>{/if}
          </button>
        {/if}
      </div>
      {#if onb}<div class="onbw"><Onboarding /></div>{/if}
      <div class="pv">
        <Preview item={shown} live={follow} onopen={() => (lightbox = Math.max(0, live.recent.findIndex((i) => i.id === shown?.id)))} onbacktolive={() => (follow = true)} />
      </div>
      <div class="rec">
        <Recent selectedId={shown?.id} onselect={pick} />
      </div>
    </section>
    {#if wide.current}
      <aside class="queue">{@render queueBody(false)}</aside>
    {/if}
  </div>
{/if}

<Sheet bind:open={queueOpen} title="Queue" width={420} snaps={[0.55, 0.92]}>
  {@render queueBody(true)}
</Sheet>

{#if lightbox !== null && live.recent.length}
  <Lightbox items={live.recent} bind:index={lightbox} onclose={() => (lightbox = null)} onremoved={removed} />
{/if}

{#if dragging}
  <div class="drop">
    <div class="dbox"><span class="icon">add_photo_alternate</span>Drop to use as input</div>
  </div>
{/if}

<style>
  .onbw {
    flex: none;
    max-height: 62%;
    overflow: auto;
    width: min(720px, 100%);
    margin: 0 auto var(--sp-3);
  }
  .onbm {
    padding: var(--sp-3) var(--sp-3) 0;
  }
  .gen {
    display: flex;
    height: 100%;
    min-height: 0;
  }
  .panel {
    flex: none;
    width: 390px;
    display: flex;
    flex-direction: column;
    min-height: 0;
    border-right: 1px solid var(--hairline);
    background: var(--bg);
    transition:
      width var(--dur) var(--ease),
      margin var(--dur) var(--ease),
      opacity var(--dur) var(--ease);
    overflow: hidden;
  }
  .panel.collapsed {
    width: 0;
    opacity: 0;
    border-right-color: transparent;
    pointer-events: none;
  }
  .scroll {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: var(--sp-4);
    width: 390px;
  }
  .foot {
    flex: none;
    width: 390px;
    padding: var(--sp-3) var(--sp-4);
    border-top: 1px solid var(--hairline);
    background: var(--bg);
  }
  .gb {
    display: flex;
    gap: var(--sp-2);
  }
  .gb :global(.go) {
    flex: 1;
  }
  .gb :global(.go:not(:disabled)) {
    font-weight: 600;
  }
  .gb :global(.go),
  .gb :global(.stop) {
    height: 42px;
  }
  .gb :global(.bulk) {
    height: 42px;
    width: 42px;
  }
  .badge {
    min-width: 20px;
    padding: 0 6px;
    margin-left: 4px;
    border-radius: var(--r-sm);
    background: var(--text-on-accent);
    color: var(--accent-strong);
    font-size: var(--fs-xs);
    line-height: 20px;
    text-align: center;
    font-variant-numeric: tabular-nums;
  }
  .main {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    position: relative;
  }
  .tools {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-3) 0;
    min-height: 44px;
  }
  .grow {
    flex: 1;
  }
  .pv {
    flex: 1;
    min-height: 0;
    position: relative;
  }
  .rec {
    flex: none;
    padding: 0 var(--sp-4) var(--sp-3);
    min-height: 0;
  }
  .queue {
    flex: none;
    width: 290px;
    border-left: 1px solid var(--hairline);
    padding: var(--sp-3);
    overflow-y: auto;
  }
  .qs {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }
  .rh {
    font-weight: 600;
    margin-top: var(--sp-2);
  }
  .qbtn {
    position: relative;
    display: grid;
    place-items: center;
    width: 40px;
    height: 40px;
    border-radius: var(--r-md);
    border: 1px solid var(--hairline);
    background: var(--scrim);
    color: var(--text);
    cursor: pointer;
    backdrop-filter: blur(6px);
    transition: transform var(--dur-fast) var(--ease);
  }
  .qbtn:active {
    transform: scale(0.94);
  }
  .qbtn.d {
    background: var(--surface-3);
  }
  .qn {
    position: absolute;
    top: -6px;
    right: -6px;
    min-width: 18px;
    padding: 0 5px;
    border-radius: var(--r-sm);
    background: var(--accent-strong);
    color: var(--text-on-accent);
    font-size: 11px;
    line-height: 18px;
    font-weight: 600;
    text-align: center;
  }
  .skel {
    display: flex;
    flex-direction: column;
    gap: var(--sp-4);
  }
  .drop {
    position: fixed;
    inset: 0;
    z-index: var(--z-modal);
    display: grid;
    place-items: center;
    background: var(--scrim);
    pointer-events: none;
  }
  .dbox {
    display: flex;
    align-items: center;
    gap: var(--sp-3);
    padding: var(--sp-5) var(--sp-6);
    border: 1px dashed var(--accent);
    border-radius: var(--r-lg);
    background: var(--surface-2);
    font-size: var(--fs-lg);
  }
  .gen.m {
    flex-direction: column;
  }
  .hdr {
    --full: min(44dvh, 105vw);
    --compact: 76px;
    flex: none;
    height: calc(var(--full) + (var(--compact) - var(--full)) * var(--p, 0));
    overflow: hidden;
    border-bottom: 1px solid var(--hairline);
    background: var(--bg);
    cursor: default;
  }
  .hdr.anim {
    transition: height var(--dur) var(--ease);
  }
  .m .pv {
    height: 100%;
  }
  .cinfo {
    position: absolute;
    top: 0;
    bottom: 0;
    left: calc(var(--sp-2) + var(--tw) + var(--sp-3));
    right: calc(40px + var(--sp-3) * 2);
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 6px;
    min-width: 0;
    font-size: var(--fs-sm);
    opacity: clamp(0, calc((var(--p, 0) - 0.55) * 3), 1);
    pointer-events: none;
  }
  .crow {
    display: flex;
    justify-content: space-between;
    gap: var(--sp-2);
    min-width: 0;
    white-space: nowrap;
  }
  .ctxt {
    overflow: hidden;
    text-overflow: ellipsis;
    font-weight: 500;
  }
  .dim {
    color: var(--text-muted);
    font-size: var(--fs-xs);
  }
  .mono {
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
  }
  .m .qbtn {
    position: absolute;
    top: var(--sp-3);
    right: var(--sp-3);
    opacity: clamp(0.5, calc(1 - var(--p, 0)), 1);
  }
  .mscroll {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    overflow-anchor: none;
    overscroll-behavior: contain;
    padding: var(--sp-4);
  }
  .mfoot {
    flex: none;
    padding: var(--sp-2) var(--sp-4);
    border-top: 1px solid var(--hairline);
    background: var(--bg);
  }
</style>
