<script lang="ts">
  import DownloadControls from './DownloadControls.svelte'
  import ExampleViewer from './ExampleViewer.svelte'
  import { downloadFailed, isOpen } from './dl'
  import { untrack } from 'svelte'
  import { Button, Chip, IconButton, InfoTip, Select, Sheet, Skeleton, toast } from '$lib/ui'
  import { api } from '$lib/api'
  import { live } from '$lib/live.svelte'
  import { session } from '$lib/session.svelte'
  import type { CivitaiFile, CivitaiImage, CivitaiModel, CivitaiVersion } from '$lib/types'
  import { models } from './store.svelte'
  import { useModel } from './use'
  import { civitaiUrl, fmtSize, sanitize, thumbUrl } from './util'

  let {
    model,
    open = $bindable(false),
    initialVersion = null,
  }: { model: CivitaiModel | null; open: boolean; initialVersion?: number | null } = $props()

  let full = $state<CivitaiModel | null>(null)
  let versionId = $state(0)
  let images = $state<CivitaiImage[]>([])
  let imgCursor = $state<string | null>(null)
  let imgLoading = $state(false)
  let showMore = $state(false)
  let otherFiles = $state(false)
  let lightIndex = $state(0)
  let lightOpen = $state(false)
  let busy = $state<Record<number, boolean>>({})
  let token = $state(true)

  const m = $derived(full ?? model)
  const version = $derived<CivitaiVersion | undefined>(m?.versions.find((v) => v.id === versionId) ?? m?.versions[0])
  const nsfw = $derived(live.settings?.showNsfw ?? false)
  const visible = $derived(images.filter((i) => nsfw || i.nsfwLevel <= 1))
  const hidden = $derived(images.length - visible.length)
  const missingMeta = $derived(visible.length > 0 && visible.every((i) => !i.meta?.prompt))
  const html = $derived(sanitize((version?.description || m?.description || '').trim()))
  const local = $derived(version ? models.list.find((x) => x.civitai?.versionId === version.id) : undefined)
  // the primary safetensors file is what most people want, the rest folds away
  const files = $derived.by(() => {
    const fs = version?.files ?? []
    const main = fs.find((f) => f.primary) ?? fs.find((f) => f.format === 'SafeTensor') ?? fs[0]
    return { main, rest: fs.filter((f) => f !== main) }
  })

  $effect(() => {
    if (!open || !model) return
    full = null
    versionId = (initialVersion && model.versions.some((v) => v.id === initialVersion) ? initialVersion : model.versions[0]?.id) ?? 0
    showMore = false
    otherFiles = false
    const id = model.id
    api
      .civitaiModel(id)
      .then((r) => {
        if (model?.id === id) full = r
      })
      .catch(() => {})
    api
      .settings()
      .then((s) => (token = !!s.civitaiToken))
      .catch(() => {})
  })

  // civitai pages repeat images now and then, a repeated id breaks the keyed grid
  function unique(list: CivitaiImage[], seen = new Set<number>()) {
    return list.filter((i) => !seen.has(i.id) && !!seen.add(i.id))
  }

  async function loadImages(reset: boolean) {
    const v = version
    if (!v || imgLoading) return
    if (reset) {
      images = unique(v.images)
      imgCursor = null
    }
    imgLoading = true
    const vid = v.id
    try {
      const r = await api.civitaiImages(vid, reset ? undefined : (imgCursor ?? undefined))
      if (vid !== version?.id) return
      images = reset ? unique(r.items) : [...images, ...unique(r.items, new Set(images.map((i) => i.id)))]
      imgCursor = r.nextCursor
    } catch {
    } finally {
      imgLoading = false
    }
  }

  $effect(() => {
    if (open && version?.id) untrack(() => void loadImages(true))
  })

  const dlFor = (fileName: string, vid: number) =>
    Object.values(live.downloads).find((d) => d.versionId === vid && isOpen(d) && (d.name === fileName || d.name.includes(fileName)))
    ?? Object.values(live.downloads).find((d) => d.versionId === vid && isOpen(d))

  async function download(fileId: number) {
    if (!version) return
    busy[fileId] = true
    try {
      await api.download(version.id, fileId)
      toast.info('Download started')
    } catch (e) {
      downloadFailed(e)
    } finally {
      busy[fileId] = false
    }
  }

  function addTrigger(w: string) {
    session.addBoilerplate(w, 'positive', 'copper')
    toast.success('Added to prompt', { description: w })
  }

  function openLight(i: CivitaiImage) {
    lightIndex = visible.indexOf(i)
    lightOpen = true
  }
  const fileMeta = (f: CivitaiFile) => [fmtSize(f.sizeKB * 1000), f.fp, f.format].filter(Boolean).join(' / ')
</script>

{#snippet fileRow(f: CivitaiFile)}
  {@const d = dlFor(f.name, version!.id)}
  <div class="file">
    <div class="fm">
      <span class="fn" title={f.name}>{f.name}</span>
      <span class="fs">{fileMeta(f)}</span>
    </div>
    {#if d}
      <div class="fp"><DownloadControls {d} compact /></div>
    {:else if local && f.primary}
      <span class="ok"><span class="icon">check</span></span>
    {:else}
      <Button size="sm" variant={f === files.main ? 'primary' : 'default'} icon="download" loading={busy[f.id]} onclick={() => download(f.id)}>Get</Button>
    {/if}
  </div>
{/snippet}

<Sheet bind:open title={m?.name ?? ''} width={960} snaps={[0.92]}>
  {#if m && version}
    <div class="detail">
      <div class="head">
        <span class="by">{m.creator?.username ?? ''}</span>
        <a class="ext" href={civitaiUrl(m.id, version.id, m.nsfw)} target="_blank" rel="noopener noreferrer">
          <span class="icon">open_in_new</span>
        </a>
        {#if version.baseModel}<span class="base">{version.baseModel}</span>{/if}
        <div class="grow"></div>
        <Select
          size="sm"
          items={m.versions.map((v) => ({ value: v.id, label: v.name, hint: v.baseModel }))}
          bind:value={versionId}
        />
        {#if local && (local.kind === 'lora' || local.kind === 'checkpoint')}
          <Button size="sm" variant="primary" icon={local.kind === 'lora' ? 'add' : 'check_circle'} onclick={() => useModel(local)}>Use</Button>
        {/if}
      </div>

      {#if html}
        <div class="desc" class:clamped={!showMore}>{@html html}</div>
        <button type="button" class="more" onclick={() => (showMore = !showMore)}>{showMore ? 'Less' : 'More'}</button>
      {/if}

      {#if version.trainedWords.length}
        <div class="words">
          {#each version.trainedWords as w}<Chip size="sm" icon="add" color="--tag-lora" label={w} title="Add to prompt" style="max-width: 320px" onclick={() => addTrigger(w)} />{/each}
          <IconButton
            icon="content_copy"
            label="Copy trigger words"
            size="sm"
            onclick={() => navigator.clipboard?.writeText(version.trainedWords.join(', ')).then(() => toast.info('Copied'))}
          />
        </div>
      {/if}

      {#if files.main}
        <div class="files">
          {@render fileRow(files.main)}
          {#if files.rest.length}
            <button type="button" class="more" onclick={() => (otherFiles = !otherFiles)}>
              {otherFiles ? 'Hide other files' : `Other files (${files.rest.length})`}
            </button>
            {#if otherFiles}
              {#each files.rest as f (f.id)}{@render fileRow(f)}{/each}
            {/if}
          {/if}
        </div>
      {/if}

      <div class="ex">
        <div class="exh">
          <span>Examples</span>
          {#if hidden}<span class="hid">{hidden} hidden</span>{/if}
          {#if missingMeta && !token}
            <InfoTip text="Civitai hides example prompts without an API token. Add one in settings." />
          {/if}
        </div>
        <div class="gal">
          {#each visible as i (i.id)}
            <button type="button" class="thumb" style="aspect-ratio: {i.width || 3} / {i.height || 4}" onclick={() => openLight(i)}>
              {#if i.type === 'video'}
                <video src={i.url} muted loop playsinline preload="metadata"></video>
                <span class="vid icon">play_circle</span>
              {:else}
                <img src={thumbUrl(i.url, 450)} alt="" loading="lazy" />
              {/if}
              {#if i.meta?.prompt}<span class="has icon" title="Has generation data">tune</span>{/if}
            </button>
          {/each}
          {#if imgLoading}
            {#each Array(4) as _}<Skeleton height="220px" radius="var(--r-md)" />{/each}
          {/if}
        </div>
        {#if imgCursor && !imgLoading}
          <Button size="sm" onclick={() => loadImages(false)}>More</Button>
        {/if}
      </div>
    </div>
  {/if}
</Sheet>

<ExampleViewer images={visible} bind:index={lightIndex} bind:open={lightOpen} />

<style>
  .detail {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    min-width: 0;
  }
  .head {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
  }
  .grow {
    flex: 1;
  }
  .by {
    color: var(--text-muted);
  }
  .ext {
    display: grid;
    color: var(--text-muted);
  }
  .ext:hover {
    color: var(--text);
  }
  .desc {
    color: var(--text-muted);
    font-size: var(--fs-sm);
    line-height: 1.5;
    overflow-wrap: anywhere;
  }
  .desc.clamped {
    max-height: 4.5em;
    overflow: hidden;
    mask-image: linear-gradient(#000 55%, transparent);
  }
  .desc :global(a) {
    color: var(--text);
    text-decoration: underline;
  }
  .desc :global(p) {
    margin: 0 0 0.5em;
  }
  .more {
    align-self: flex-start;
    padding: 0;
    border: 0;
    background: none;
    color: var(--text-muted);
    font: inherit;
    font-size: var(--fs-sm);
    cursor: pointer;
  }
  .more:hover {
    color: var(--text);
  }
  .words {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 4px;
  }
  .files {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }
  .file {
    position: relative;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-3);
    border: 1px solid var(--hairline);
    border-radius: var(--r-md);
    overflow: hidden;
  }
  .fm {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  .fn {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: var(--fs-sm);
  }
  .fs {
    color: var(--text-faint);
    font-size: var(--fs-xs);
  }
  .ok {
    display: grid;
    color: var(--success);
  }
  .fp {
    flex: 1 1 240px;
    min-width: 0;
  }
  .exh {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    margin-bottom: var(--sp-2);
  }
  .gal {
    columns: 4 160px;
    column-gap: var(--sp-2);
    margin-bottom: var(--sp-2);
  }
  .gal > :global(*) {
    break-inside: avoid;
    margin-bottom: var(--sp-2);
  }
  .thumb {
    position: relative;
    display: block;
    width: 100%;
    padding: 0;
    border: 1px solid var(--hairline);
    border-radius: var(--r-md);
    background: var(--surface-3);
    overflow: hidden;
    cursor: pointer;
  }
  .thumb:active {
    transform: scale(0.98);
  }
  .thumb img,
  .thumb video {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .vid {
    position: absolute;
    left: 50%;
    top: 50%;
    translate: -50% -50%;
    color: var(--text);
    font-size: 36px;
    pointer-events: none;
  }
  .base {
    padding: 1px 6px;
    border-radius: var(--r-sm);
    background: var(--surface-3);
    color: var(--text-muted);
    font-size: var(--fs-xs);
  }
  .hid {
    color: var(--text-faint);
    font-size: var(--fs-xs);
  }
  .has {
    position: absolute;
    right: 4px;
    bottom: 4px;
    padding: 2px;
    border-radius: var(--r-sm);
    background: var(--scrim);
    color: var(--text);
    font-size: 16px;
  }
</style>
