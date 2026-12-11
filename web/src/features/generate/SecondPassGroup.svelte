<script lang="ts">
  import LoraPicker from '$features/models/LoraPicker.svelte'
  import ModelSelect from '$features/models/ModelSelect.svelte'
  import TextInput from '$features/shell/TextInput.svelte'
  import { session } from '$lib/session.svelte'
  import type { Family, FamilyInfo, GenParams } from '$lib/types'
  import { Field, NumberField, Segmented, Select, Slider, type SliderZone } from '$lib/ui'
  import Group from './Group.svelte'

  let { p, info: mainInfo }: { p: GenParams; info: FamilyInfo } = $props()
  const sp = $derived(p.secondPass)

  // a refiner on another family (e.g. an anima image finished by krea 2) uses that family's lists and defaults
  const NAMES: Record<Family, string> = { illustrious: 'Illustrious', anima: 'Anima', krea2: 'Krea 2' }
  const ref = $derived<Family>(sp.family && sp.family !== p.family ? sp.family : p.family)
  const cross = $derived(ref !== p.family)
  const info = $derived(session.presets?.families[ref] ?? mainInfo)
  const refiners = $derived([
    { value: p.family, label: 'Same' },
    ...(Object.keys(session.presets?.families ?? {}) as Family[]).filter((f) => f !== p.family).map((f) => ({ value: f, label: NAMES[f] ?? f })),
  ])
  function setRefiner(f: Family) {
    if (f === ref) return
    const d = session.presets?.families[f]?.defaults
    Object.assign(sp, {
      family: f === p.family ? null : f,
      model: null,
      sampler: null,
      scheduler: null,
      cfg: f === p.family ? null : (d?.cfg ?? null),
      steps: d?.secondPass.steps ?? sp.steps,
      denoise: d?.secondPass.denoise ?? sp.denoise,
      loras: f === p.family ? null : (sp.loras ?? []),
    })
  }

  let lastModel = ''
  const mode = $derived(sp.upscaler === 'latent' ? 'latent' : 'model')
  function setMode(m: string) {
    if (m === 'latent') {
      if (sp.upscaler !== 'latent') lastModel = sp.upscaler
      sp.upscaler = 'latent'
    } else sp.upscaler = lastModel || info.defaults.secondPass.upscaler
  }
  const same = '__same'
  // latent upscales stay blurry below 0.5, so the pipeline raises them to it
  const denoiseZones = $derived.by((): SliderZone[] => [
    sp.upscaler?.startsWith('latent') ? { to: 0.49, tone: 'danger', hint: 'Latent runs at 0.5' } : { to: 0.15, tone: 'muted', hint: 'Subtle' },
    { from: 0.62, tone: 'warn', hint: 'Changes composition' },
  ])
</script>

<Group id="second" title="Second pass" icon="layers" toggleable bind:enabled={p.secondPass.enabled}>
  <Field label="Refiner" info="Another model family can redraw the result, with its own text encoder, prompt and LoRAs. Anima and Krea 2 share latents, so a latent upscale carries over between them.">
    {#snippet children()}
      <Segmented items={refiners} value={ref} onchange={setRefiner} full />
    {/snippet}
  </Field>
  <Field label="Upscaler" info="Latent resizes in latent space. A model upscales pixels, then resamples.">
    {#snippet children()}
      <Segmented items={[{ value: 'model', label: 'Model' }, { value: 'latent', label: 'Latent' }]} value={mode} onchange={setMode} full />
    {/snippet}
  </Field>
  {#if mode === 'model'}
    <ModelSelect kind="upscaler" bind:value={sp.upscaler} />
  {/if}
  <Field label="Scale" info="Size multiplier of the second pass.">
    {#snippet children()}
      <Slider bind:value={sp.scale} min={1} max={4} step={0.05} defaultValue={1.5} zones={[{ from: 2.05, tone: 'warn', hint: 'Duplication risk' }]} />
    {/snippet}
  </Field>
  <Field label="Steps">
    {#snippet children()}
      <Slider bind:value={sp.steps} min={1} max={60} step={1} defaultValue={15} />
    {/snippet}
  </Field>
  <Field label="Denoise" info="How much the second pass may change the image.">
    {#snippet children()}
      <Slider bind:value={sp.denoise} min={0} max={1} step={0.01} defaultValue={0.35} zones={denoiseZones} />
    {/snippet}
  </Field>
  <div class="two">
    <Field label="Sampler" info="Same keeps the main sampler.">
      {#snippet children(id)}
        <Select
          {id}
          items={[{ value: same, label: cross ? 'Default' : 'Same' }, ...info.samplers]}
          value={sp.sampler ?? same}
          onchange={(v) => (sp.sampler = v === same ? null : v)}
        />
      {/snippet}
    </Field>
    <Field label="Scheduler">
      {#snippet children(id)}
        <Select
          {id}
          items={[{ value: same, label: cross ? 'Default' : 'Same' }, ...info.schedulers]}
          value={sp.scheduler ?? same}
          onchange={(v) => (sp.scheduler = v === same ? null : v)}
        />
      {/snippet}
    </Field>
  </div>
  <div class="two">
    <Field label="CFG" info={cross ? "Defaults to the refiner family's CFG." : 'Defaults to the main CFG.'}>
      {#snippet children(id)}
        <NumberField {id} value={sp.cfg ?? (cross ? info.defaults.cfg : p.cfg)} min={1} max={30} step={0.5} onchange={(v) => (sp.cfg = !cross && v === p.cfg ? null : v)} />
      {/snippet}
    </Field>
    <Field label="Model" info={cross ? `Empty uses the ${NAMES[ref]} default model.` : 'Optional checkpoint for the second pass.'}>
      {#snippet children()}
        <ModelSelect kind="checkpoint" family={ref} allowNone bind:value={() => sp.model ?? '', (v) => (sp.model = v || null)} />
      {/snippet}
    </Field>
  </div>
  {#if cross}
    <Field label="Prompt" info="Read by the refiner's own text encoder. Empty reuses the main prompt.">
      {#snippet children(id)}
        <TextInput {id} multiline rows={3} bind:value={() => sp.prompt ?? '', (v) => (sp.prompt = v || null)} placeholder="Same as main" />
      {/snippet}
    </Field>
    <LoraPicker family={ref} bind:loras={() => sp.loras ?? [], (v) => (sp.loras = v)} />
  {/if}
</Group>

<style>
  .two {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: var(--sp-3);
  }
</style>
