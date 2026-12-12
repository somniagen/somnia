<script lang="ts">
  import { fade } from 'svelte/transition'
  import { live } from '$lib/live.svelte'
  import type { GalleryItem } from '$lib/types'
  import { EmptyState, Spinner, reducedMotion } from '$lib/ui'
  import { eta, statusText } from '$features/shell/status'
  import ImageActions from './ImageActions.svelte'

  let {
    item,
    live: showLive,
    onopen,
    onbacktolive,
    onswipe,
    pos,
  }: {
    item: GalleryItem | null
    live: boolean
    onopen?: () => void
    onbacktolive?: () => void
    // horizontal touch swipe, 1 toward older results, -1 toward newer
    onswipe?: (dir: 1 | -1) => void
    pos?: string
  } = $props()

  const cur = $derived(live.current)
  const job = $derived(live.running)
  const running = $derived(!!cur || !!job)
  const showingLive = $derived(running && showLive)
  const src = $derived(showingLive ? live.preview : (item?.url ?? null))
  const dur = $derived(reducedMotion.current ? 0 : 260)

  let fw = $state(0)
  let fh = $state(0)
  let nat = $state<[number, number] | null>(null)
  const area = $derived.by(() => {
    const r = showingLive ? cur?.region : null
    if (!r || !nat || !fw || !fh) return null
    const s = Math.min(fw / nat[0], fh / nat[1])
    const w = nat[0] * s
    const h = nat[1] * s
    return { left: (fw - w) / 2, x: r.x * w, top: (fh - h) / 2 + r.y * h, width: r.w * w, height: r.h * h }
  })

  let sx = 0
  let sy = 0
  let swiped = false
  function down(e: PointerEvent) {
    if (e.pointerType !== 'touch' || !onswipe) return
    sx = e.clientX
    sy = e.clientY
  }
  function up(e: PointerEvent) {
    if (e.pointerType !== 'touch' || !onswipe || !sx) return
    const dx = e.clientX - sx
    const dy = e.clientY - sy
    sx = 0
    if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.5) return
    swiped = true
    setTimeout(() => (swiped = false), 350)
    onswipe(dx < 0 ? 1 : -1)
  }
  function open() {
    if (!swiped) onopen?.()
  }
</script>

<div class="stage">
  <div class="frame" role="presentation" class:swipe={!!onswipe} bind:clientWidth={fw} bind:clientHeight={fh} onpointerdown={down} onpointerup={up} onpointercancel={() => (sx = 0)}>
    {#each src ? [src] : [] as s (s)}
      <button type="button" class="imgbtn" class:alpha={!showingLive && item?.alpha} onclick={open} disabled={showingLive} transition:fade={{ duration: dur }}>
        <img
          src={s}
          alt=""
          draggable="false"
          onload={(e) => {
            const im = e.currentTarget as HTMLImageElement
            if (s === src) nat = [im.naturalWidth, im.naturalHeight]
          }}
        />
      </button>
    {/each}

    {#if area}
      <div class="area" style="left: calc({area.left}px * var(--shift, 1) + {area.x}px); top: {area.top}px; width: {area.width}px; height: {area.height}px"></div>
    {/if}

    {#if showingLive && !src}
      <div class="wait">
        <Spinner size={22} label="" />
        <span>{statusText(cur)}</span>
      </div>
    {:else if !src}
      <EmptyState icon="image" title="Nothing yet" description="Results appear here." />
    {/if}

    {#if showingLive && cur}
      <div class="hud">
        <span class="phase">{statusText(cur)}</span>
        {#if cur.phase !== 'load'}<span class="mono">{Math.round(cur.overall * 100)}%</span>{/if}
        {#if eta(cur.etaSec)}<span class="mono dim">{eta(cur.etaSec)}</span>{/if}
      </div>
    {:else if running && !showLive}
      <button type="button" class="back" onclick={onbacktolive}>
        <span class="icon">sensors</span>
        Live
      </button>
    {/if}

    {#if pos && !showingLive}<div class="pos mono">{pos}</div>{/if}

    {#if !showingLive && item}
      <div class="bar">
        <div class="meta mono">{item.width}x{item.height} / {item.seed}</div>
        <ImageActions {item} editorLabel="Open" />
      </div>
    {/if}
  </div>
</div>

<style>
  .stage {
    position: relative;
    width: 100%;
    height: 100%;
    min-height: 0;
    display: grid;
    place-items: center;
    padding: var(--sp-4);
  }
  .frame {
    position: relative;
    width: 100%;
    height: 100%;
    min-width: 0;
    min-height: 0;
    border-radius: var(--r-lg);
    overflow: hidden;
    background: var(--surface-1);
    border: 1px solid var(--hairline);
    display: grid;
    place-items: center;
  }
  .imgbtn {
    position: absolute;
    inset: 0;
    padding: 0;
    border: 0;
    background: none;
    cursor: zoom-in;
    display: block;
  }
  .imgbtn:disabled {
    cursor: default;
  }
  .imgbtn.alpha {
    display: grid;
    place-items: center;
  }
  .alpha img {
    width: auto;
    height: auto;
    max-width: 100%;
    max-height: 100%;
    background: var(--checker);
  }
  img {
    width: 100%;
    height: 100%;
    object-fit: contain;
    display: block;
    user-select: none;
  }
  .area {
    position: absolute;
    pointer-events: none;
    outline: 1.5px solid var(--accent-strong);
    box-shadow:
      0 0 0 100000px rgb(0 0 0 / 0.3),
      0 0 18px 2px var(--accent-glow);
    transition:
      left 0.2s ease,
      top 0.2s ease,
      width 0.2s ease,
      height 0.2s ease;
  }
  /* fading a second outline keeps the huge scrim shadow from repainting every frame */
  .area::after {
    content: '';
    position: absolute;
    inset: 0;
    outline: 1.5px solid var(--accent);
    opacity: 0;
    will-change: opacity;
    animation: breathe 1.4s steps(84) infinite;
  }
  @keyframes breathe {
    50% {
      opacity: 1;
    }
  }
  .wait {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--sp-3);
    color: var(--text-muted);
    font-size: var(--fs-sm);
  }
  .hud {
    position: absolute;
    left: var(--sp-3);
    bottom: var(--sp-3);
    display: flex;
    align-items: center;
    gap: var(--sp-3);
    padding: 4px var(--sp-3);
    border-radius: var(--r-md);
    background: var(--scrim);
    border: 1px solid var(--hairline);
    font-size: var(--fs-xs);
    backdrop-filter: blur(6px);
  }
  .pos {
    position: absolute;
    top: var(--sp-3);
    left: 50%;
    transform: translateX(-50%);
    padding: 2px var(--sp-2);
    border-radius: var(--r-sm);
    background: var(--scrim);
    font-size: var(--fs-xs);
    color: var(--text-muted);
    pointer-events: none;
  }
  .swipe {
    touch-action: pan-y pinch-zoom;
  }
  .mono {
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
  }
  .dim {
    color: var(--text-muted);
  }
  .phase {
    font-weight: 500;
  }
  .back {
    position: absolute;
    left: var(--sp-3);
    top: var(--sp-3);
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 4px var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--hairline);
    background: var(--scrim);
    color: var(--text);
    font: inherit;
    font-size: var(--fs-xs);
    cursor: pointer;
    backdrop-filter: blur(6px);
  }
  .back .icon {
    font-size: 16px;
  }
  .bar {
    position: absolute;
    left: 50%;
    bottom: var(--sp-3);
    transform: translateX(-50%);
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: 2px var(--sp-2);
    border-radius: var(--r-lg);
    background: var(--scrim);
    border: 1px solid var(--hairline);
    backdrop-filter: blur(8px);
    max-width: calc(100% - 16px);
    opacity: 0.95;
  }
  .meta {
    font-size: var(--fs-xs);
    color: var(--text-muted);
    padding: 0 var(--sp-2);
    white-space: nowrap;
  }
  @media (max-width: 640px) {
    .stage {
      padding: var(--sp-2);
    }
    .meta {
      display: none;
    }
    .hud {
      display: none;
    }
    .bar,
    .back,
    .pos,
    .wait,
    .frame > :global(.empty) {
      opacity: clamp(0, calc(1 - var(--p, 0) * 3), 1);
    }
    /* the collapsed header slides the image to the left edge to make room for its status */
    .frame {
      --shift: calc(1 - var(--p, 0));
    }
    img {
      object-position: calc(50% * var(--shift)) 50%;
    }
  }
</style>
