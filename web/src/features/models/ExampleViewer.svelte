<script lang="ts">
  import { Button, IconButton, InfoTip, Modal, Spinner, mobile, toast } from '$lib/ui'
  import { api } from '$lib/api'
  import { live } from '$lib/live.svelte'
  import { session } from '$lib/session.svelte'
  import type { CivitaiExampleParams, CivitaiImage, CivitaiResource } from '$lib/types'
  import DownloadControls from './DownloadControls.svelte'
  import { downloadFailed, isOpen } from './dl'
  import { models } from './store.svelte'
  import { thumbUrl } from './util'

  // civitai example lightbox: generation data, the resources it used and how they map locally, one click reuse
  let { images, index = $bindable(0), open = $bindable(false) }: { images: CivitaiImage[]; index: number; open: boolean } = $props()

  const cache = new Map<number, CivitaiExampleParams>()
  let parsed = $state<CivitaiExampleParams | null>(null)
  let loading = $state(false)
  let negOpen = $state(false)
  // ids whose full size image finished loading; a set, so a late load of the image left behind cannot hide the current one
  let loaded = $state<Record<number, boolean>>({})
  // ids whose full size image failed, the preview is shown sharp instead
  let failed = $state<Record<number, boolean>>({})

  // a cached image can finish before the load handler is attached
  function ready(node: HTMLImageElement, id: number) {
    if (node.complete && node.naturalWidth) loaded[id] = true
  }
  let busy = $state<Record<number, boolean>>({})

  const img = $derived(images[index] as CivitaiImage | undefined)
  const meta = $derived(img?.meta ?? null)
  const missing = $derived(parsed?.resources.filter((r) => !r.local) ?? [])
  const subs = $derived(parsed?.resources.filter((r) => r.substitute) ?? [])

  async function load(i: CivitaiImage | undefined, fresh = false) {
    if (!i?.meta) {
      parsed = null
      return
    }
    const hit = !fresh && cache.get(i.id)
    if (hit) {
      parsed = hit
      return
    }
    loading = true
    try {
      const r = await api.civitaiParams(i.meta, i.width, i.height)
      cache.set(i.id, r)
      if (img?.id === i.id) parsed = r
    } catch {
      if (img?.id === i.id) parsed = null
    } finally {
      loading = false
    }
  }

  $effect(() => {
    if (!open) return
    negOpen = false
    void load(img)
  })

  // a finished install resolves the missing resource without reopening
  let seen = 0
  $effect(() => {
    const n = models.list.length
    if (open && n !== seen && seen && missing.length) {
      cache.clear()
      void load(img, true)
    }
    seen = n
  })

  function step(d: number) {
    const n = index + d
    if (n >= 0 && n < images.length) index = n
  }

  const copy = (t: string) => navigator.clipboard?.writeText(t).then(() => toast.info('Copied'))

  function useAll() {
    if (!parsed) return
    const undo = session.applyParamsWithUndo(parsed.params)
    const desc = [
      ...subs.map((r) => `${r.modelName ?? r.name}: using ${models.get(r.local!)?.civitai?.versionName ?? models.get(r.local!)?.name} instead of ${r.versionName ?? r.name}`),
      ...(missing.length ? [`${missing.length} missing`] : []),
    ].join('\n')
    toast.success('Generation settings applied', { description: desc || undefined, action: { label: 'Undo', run: undo } })
  }
  function usePrompt() {
    if (!meta?.prompt && !parsed?.params.prompt) return
    session.setPrompt(parsed?.params.prompt ?? String(meta?.prompt ?? ''), parsed?.params.negative ?? meta?.negativePrompt)
    toast.success('Prompt applied')
  }

  const dlFor = (r: CivitaiResource) => (r.versionId ? Object.values(live.downloads).find((d) => d.versionId === r.versionId && isOpen(d)) : undefined)

  async function install(r: CivitaiResource) {
    if (!r.versionId || busy[r.versionId]) return
    busy[r.versionId] = true
    try {
      await api.download(r.versionId)
    } catch (e) {
      downloadFailed(e)
    } finally {
      busy[r.versionId] = false
    }
  }
  async function installAll() {
    const todo = missing.filter((r) => r.versionId && !dlFor(r))
    await Promise.all(todo.map(install))
    if (todo.length) toast.info(`Installing ${todo.length}`, { description: 'Settings update when they finish' })
  }

  const ICON: Record<string, string> = { lora: 'deployed_code', checkpoint: 'neurology', embedding: 'text_fields' }
  const label = (r: CivitaiResource) => r.modelName || r.name || `#${r.versionId}`

  // compact display of what the image ran with
  const rows = $derived.by(() => {
    const p = parsed?.params
    const m = meta ?? {}
    const out: [string, string][] = []
    const add = (k: string, v: unknown) => v !== undefined && v !== null && v !== '' && out.push([k, String(v)])
    add('Sampler', m.sampler ?? p?.sampler)
    add('Schedule', m['Schedule type'] ?? p?.scheduler)
    add('Steps', m.steps ?? p?.steps)
    add('CFG', m.cfgScale ?? p?.cfg)
    add('Seed', m.seed ?? p?.seed)
    add('Size', m.Size ?? (m.width && m.height ? `${m.width}x${m.height}` : p ? `${p.width}x${p.height}` : null))
    add('Clip skip', m.clipSkip ?? m['Clip skip'])
    const sp = p?.secondPass
    if (sp?.enabled) add('Hires', `${sp.scale}x ${m['Hires upscaler'] ?? sp.upscaler}, ${sp.steps} steps, ${sp.denoise}`)
    const det = p?.detailers?.filter((d) => d.enabled) ?? []
    if (det.length) add('Detailer', det.map((d) => String(m['ADetailer model'] ?? d.detector.split('/').pop())).join(', '))
    if (p?.rng) add('RNG', p.rng.toUpperCase())
    return out
  })
</script>

<svelte:window
  onkeydown={(e) => {
    if (!open) return
    if (e.key === 'ArrowLeft') step(-1)
    else if (e.key === 'ArrowRight') step(1)
  }}
/>

<Modal bind:open title="" width={1100}>
  {#if img}
    <div class="lb" class:stack={mobile.current}>
      <div class="lbi">
        {#if img.type === 'video'}
          <video src={img.url} controls loop autoplay muted playsinline></video>
        {:else}
          <img class="ph" class:sharp={failed[img.id]} src={thumbUrl(img.url, 450)} alt="" style="aspect-ratio: {img.width} / {img.height}" />
          {#key img.id}
            {@const id = img.id}
            <img
              class="hi"
              class:on={loaded[id]}
              src={img.url}
              alt=""
              style="aspect-ratio: {img.width} / {img.height}"
              use:ready={id}
              onload={() => (loaded[id] = true)}
              onerror={() => (failed[id] = true)}
            />
          {/key}
        {/if}
        <div class="nav">
          <IconButton icon="chevron_left" label="Previous" variant="default" disabled={index <= 0} onclick={() => step(-1)} />
          <IconButton icon="chevron_right" label="Next" variant="default" disabled={index >= images.length - 1} onclick={() => step(1)} />
        </div>
      </div>
      <div class="lbm">
        {#if img.username}<span class="by">{img.username}</span>{/if}
        {#if meta}
          {#if parsed?.params.prompt || meta.prompt}
            <div class="blk">
              <p class="pr">{meta.prompt ?? parsed?.params.prompt}</p>
              <IconButton icon="content_copy" label="Copy prompt" size="sm" onclick={() => copy(String(meta.prompt ?? parsed?.params.prompt))} />
            </div>
          {/if}
          {#if meta.negativePrompt}
            <button type="button" class="negh" onclick={() => (negOpen = !negOpen)}>
              <span class="icon">{negOpen ? 'expand_less' : 'expand_more'}</span>Negative
            </button>
            {#if negOpen}<p class="pr neg">{meta.negativePrompt}</p>{/if}
          {/if}

          {#if rows.length}
            <dl class="kv">
              {#each rows as [k, v] (k)}<dt>{k}</dt><dd>{v}</dd>{/each}
            </dl>
          {/if}

          {#if loading && !parsed}
            <Spinner size={18} />
          {:else if parsed?.resources.length}
            {#if missing.length}
              <div class="warn">
                <span class="icon">warning</span>
                <span class="wt">{missing.length} missing</span>
                {#if missing.some((r) => r.versionId && !dlFor(r))}
                  <Button size="sm" icon="download" onclick={installAll}>Install all</Button>
                {/if}
              </div>
            {/if}
            <div class="res">
              {#each parsed.resources as r, ri (ri)}
                {@const d = dlFor(r)}
                <div class="rrow">
                  <span class="icon ric">{ICON[r.kind] ?? 'extension'}</span>
                  <div class="rm">
                    <span class="rn" title={label(r)}>{label(r)}</span>
                    <span class="rs">
                      {r.versionName ?? ''}{r.weight != null && r.kind === 'lora' ? `  ${r.weight}` : ''}
                    </span>
                  </div>
                  {#if d}
                    <div class="rdl"><DownloadControls {d} compact /></div>
                  {:else if r.local && !r.substitute}
                    <span class="ok icon" title="Installed">check</span>
                  {:else if r.substitute}
                    <span class="sub" title="Another version of this model is installed and used instead">
                      {models.get(r.local!)?.civitai?.versionName ?? 'other version'}
                    </span>
                    {#if r.versionId}<IconButton icon="download" label="Get this exact version" size="sm" onclick={() => install(r)} />{/if}
                  {:else if r.versionId}
                    <Button size="sm" icon="download" loading={busy[r.versionId]} onclick={() => install(r)}>Get</Button>
                  {:else}
                    <span class="miss" title="Not found on Civitai by name or hash">Unknown</span>
                  {/if}
                </div>
              {/each}
            </div>
          {/if}

          <div class="acts">
            <Button size="sm" variant="primary" icon="tune" disabled={!parsed} loading={loading && !parsed} onclick={useAll}>Use all</Button>
            <Button size="sm" icon="edit_note" onclick={usePrompt}>Prompt only</Button>
            <InfoTip text="Use all copies prompt, negative, sampler, seed, size, hires, detailer and LoRAs at their weights, and draws noise like the source UI so the same seed lands close. Missing models fall back to another installed version of the same Civitai model." />
          </div>
        {:else}
          <p class="pl">No generation data</p>
        {/if}
      </div>
    </div>
  {/if}
</Modal>

<style>
  .lb {
    display: grid;
    grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr);
    gap: var(--sp-4);
  }
  .lb.stack {
    grid-template-columns: 1fr;
  }
  .lb.stack .lbm {
    max-height: none;
    overflow: visible;
  }
  .lb.stack .lbi img,
  .lb.stack .lbi video {
    max-height: 55dvh;
  }
  .lbi {
    position: relative;
    display: grid;
    place-items: center;
    min-height: 200px;
    background: var(--surface-1);
    border-radius: var(--r-md);
    overflow: hidden;
  }
  .lbi > img,
  .lbi > video {
    grid-area: 1 / 1;
    max-width: 100%;
    max-height: 76vh;
    object-fit: contain;
  }
  .ph {
    width: 100%;
    filter: blur(6px);
  }
  .ph.sharp {
    filter: none;
  }
  /* the blur filter puts the preview in its own paint layer, above a plain sibling: lift the full image over it */
  .hi {
    position: relative;
    z-index: 1;
    opacity: 0;
    transition: opacity var(--dur) var(--ease);
  }
  .hi.on {
    opacity: 1;
  }
  .nav {
    position: absolute;
    z-index: 2;
    inset: auto 0 8px 0;
    display: flex;
    justify-content: space-between;
    padding: 0 8px;
    pointer-events: none;
  }
  .nav :global(button) {
    pointer-events: auto;
  }
  .lbm {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    min-width: 0;
    max-height: 76vh;
    overflow-y: auto;
  }
  .by {
    color: var(--text-muted);
    font-size: var(--fs-sm);
  }
  .blk {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-1);
  }
  .pr {
    flex: 1;
    margin: 0;
    font-size: var(--fs-sm);
    line-height: 1.5;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .neg {
    color: var(--text-muted);
  }
  .negh {
    display: inline-flex;
    align-items: center;
    align-self: flex-start;
    gap: 2px;
    padding: 0;
    border: 0;
    background: none;
    color: var(--text-muted);
    font: inherit;
    font-size: var(--fs-sm);
    cursor: pointer;
  }
  .negh:hover {
    color: var(--text);
  }
  .negh .icon {
    font-size: 18px;
  }
  .kv {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: 2px var(--sp-3);
    margin: 0;
    font-size: var(--fs-xs);
  }
  .kv dt {
    color: var(--text-faint);
  }
  .kv dd {
    margin: 0;
    overflow-wrap: anywhere;
  }
  .warn {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-3);
    border: 1px solid var(--hairline);
    border-radius: var(--r-md);
    background: var(--surface-1);
    color: var(--warning);
    font-size: var(--fs-sm);
  }
  .warn .icon {
    font-size: 18px;
  }
  .wt {
    flex: 1;
  }
  .res {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .rrow {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-2);
    min-height: 32px;
  }
  .ric {
    color: var(--text-faint);
    font-size: 18px;
  }
  .rm {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  .rn {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: var(--fs-sm);
  }
  .rs {
    color: var(--text-faint);
    font-size: var(--fs-xs);
    white-space: pre;
  }
  .rdl {
    flex: 1 1 100%;
    min-width: 0;
  }
  .ok {
    color: var(--success);
    font-size: 18px;
  }
  .sub {
    color: var(--warning);
    font-size: var(--fs-xs);
  }
  .miss {
    color: var(--danger);
    font-size: var(--fs-xs);
  }
  .pl {
    margin: 0;
    color: var(--text-muted);
    font-size: var(--fs-sm);
  }
  .acts {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-2);
    margin-top: var(--sp-1);
  }
</style>
