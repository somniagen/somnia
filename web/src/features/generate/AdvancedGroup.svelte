<script lang="ts">
  import ModelSelect from '$features/models/ModelSelect.svelte'
  import { session } from '$lib/session.svelte'
  import type { GenParams } from '$lib/types'
  import { Button, Field, NumberField, Segmented, Slider, Toggle, toast } from '$lib/ui'
  import Group from './Group.svelte'

  let { p }: { p: GenParams } = $props()
  // krea 2 runs plain cfg (or apg), the sdxl / anima extras do nothing there
  const krea = $derived(p.family === 'krea2')

  function reset() {
    const before = $state.snapshot(p) as GenParams
    session.resetDefaults()
    toast.info('Reset to defaults', {
      action: {
        label: 'Undo',
        run: () => {
          if (session.params) Object.assign(session.params, before)
        },
      },
    })
  }
</script>

<Group id="advanced" title="Advanced" icon="tune">
  {#if !krea}
    <Field label="Clip skip" info="Skips the last text encoder layers. 2 is typical for Illustrious.">
      {#snippet children(id)}<NumberField {id} bind:value={p.clipSkip} min={1} max={12} step={1} />{/snippet}
    </Field>
    <Field label="PAG" info="Perturbed attention guidance. Sharper structure for one extra pass per step (on Anima the safe variant, first 70% of steps).">
      {#snippet trailing()}<Toggle bind:checked={p.pag.enabled} size="sm" aria-label="PAG" />{/snippet}
      {#snippet children()}
        <Slider bind:value={p.pag.scale} min={0} max={10} step={0.1} disabled={!p.pag.enabled} defaultValue={3} zones={[{ from: 5.05, tone: 'warn', hint: 'Artifacts' }]} />
      {/snippet}
    </Field>
    <Field label="CFG rescale" info="Reduces over-saturation at high CFG. 0 is off.">
      {#snippet children()}<Slider bind:value={p.cfgRescale} min={0} max={1} step={0.05} defaultValue={0} />{/snippet}
    </Field>
  {/if}
  {#if p.family === 'anima'}
    <Field label="NAG" info="Normalized attention guidance. Applies the negative prompt inside attention on the first half of the steps, so negatives work even at CFG 1 (turbo LoRAs). Almost free.">
      {#snippet trailing()}<Toggle bind:checked={() => !!p.nag?.enabled, (v) => (p.nag = { scale: p.nag?.scale ?? 2, enabled: v })} size="sm" aria-label="NAG" />{/snippet}
      {#snippet children()}
        <Slider bind:value={() => p.nag?.scale ?? 2, (v) => (p.nag = { enabled: p.nag?.enabled ?? false, scale: v })} min={1} max={5} step={0.1} disabled={!p.nag?.enabled} defaultValue={2} />
      {/snippet}
    </Field>
  {:else if !krea}
    <Field label="FreeU" info="Reweights the UNet's backbone and skip features. Crisper detail and stronger contrast, but it can override colors from the prompt on some models (WAI). Free.">
      {#snippet trailing()}<Toggle bind:checked={() => !!p.freeu, (v) => (p.freeu = v)} size="sm" aria-label="FreeU" />{/snippet}
      {#snippet children()}{/snippet}
    </Field>
  {/if}
  <Field label="APG" info="Adaptive projected guidance. Drops the part of CFG that oversaturates and burns, so higher CFG stays clean. Free.">
    {#snippet trailing()}<Toggle bind:checked={() => !!p.apg, (v) => (p.apg = v)} size="sm" aria-label="APG" />{/snippet}
    {#snippet children()}{/snippet}
  </Field>
  {#if !krea}
    <Field label="Detail daemon" info="Tells the model a slightly lower noise level in the middle of the run, so it leaves more fine detail. 0.1 is subtle, above 0.25 gets noisy. Free.">
      {#snippet trailing()}<Toggle bind:checked={() => !!p.detail?.enabled, (v) => (p.detail = { amount: p.detail?.amount ?? 0.1, enabled: v })} size="sm" aria-label="Detail daemon" />{/snippet}
      {#snippet children()}
        <Slider bind:value={() => p.detail?.amount ?? 0.1, (v) => (p.detail = { enabled: p.detail?.enabled ?? false, amount: v })} min={0} max={0.5} step={0.01} disabled={!p.detail?.enabled} defaultValue={0.1} />
      {/snippet}
    </Field>
    {#if p.family === 'anima'}
      <Field label="Layer skip" info="Anima-2.9B only: skips the 12 blocks it added to base Anima on the early layout steps. About 15% faster, the layout comes from base Anima.">
        {#snippet trailing()}<Toggle bind:checked={() => !!p.layerSkip, (v) => (p.layerSkip = v)} size="sm" aria-label="Layer skip" />{/snippet}
        {#snippet children()}{/snippet}
      </Field>
      <Field label="2x decoder" info="Decodes through spacepxl's 2x upscale Wan decoder and downscales back, which removes Wan's speckle and grain. Trained on photos, so line art may soften. Needs a 500 MB download.">
        {#snippet trailing()}<Toggle bind:checked={() => !!p.vae2x, (v) => (p.vae2x = v)} size="sm" aria-label="2x decoder" />{/snippet}
        {#snippet children()}{/snippet}
      </Field>
    {/if}
    <Field
      label="Guidance interval"
      info={p.family === 'anima'
        ? 'Below the halfway noise level the positive and negative predictions agree, so late steps run once and reuse the last guidance. About 15% faster, practically identical.'
        : 'Applies CFG only in the middle noise range (sigma 0.28 to 5.42), the rest runs once. Faster, with a more natural composition and less burn.'}
    >
      {#snippet trailing()}<Toggle bind:checked={() => !!p.guidanceInterval, (v) => (p.guidanceInterval = v)} size="sm" aria-label="Guidance interval" />{/snippet}
      {#snippet children()}{/snippet}
    </Field>
    <Field
      label="Step cache"
      info={p.family === 'anima'
        ? "Reuses the model's deep work on steps that barely change. Light is about 1.5x faster with almost no difference, Fast about 2x with small detail changes. Forecast predicts most steps from the earlier ones (about 1.75x, needs 12+ steps)."
        : "Reuses the model's deep work on steps that barely change. Light is about 1.5x faster with almost no difference, Fast about 2x with small detail changes."}
    >
      {#snippet children()}
        <Segmented
          items={[
            { value: 0, label: 'Off' },
            { value: 1, label: 'Light' },
            { value: 2, label: 'Fast' },
            ...(p.family === 'anima' ? [{ value: 3, label: 'Forecast' }] : []),
          ]}
          bind:value={() => p.stepCache ?? 0, (v) => (p.stepCache = v)}
          full
        />
      {/snippet}
    </Field>
    <Field label="Guidance cache" info="Reuses the CFG guidance on late steps so they run once instead of twice. Light is about 1.2x faster, Fast about 1.3x, both with tiny detail changes. Needs 12+ steps, combines with step cache, off with PAG.">
      {#snippet children()}
        <Segmented
          items={[
            { value: 0, label: 'Off' },
            { value: 1, label: 'Light' },
            { value: 2, label: 'Fast' },
          ]}
          bind:value={() => p.cfgCache ?? 0, (v) => (p.cfgCache = v)}
          full
        />
      {/snippet}
    </Field>
  {/if}
  <Field label="VAE" info="Empty uses the VAE built into the checkpoint.">
    {#snippet children()}
      <ModelSelect kind="vae" family={p.family} allowNone bind:value={() => p.vae ?? '', (v) => (p.vae = v || null)} />
    {/snippet}
  </Field>
  {#if p.family !== 'illustrious'}
    <Field label="Text encoder" info="Language model used to read the prompt.">
      {#snippet children()}
        <ModelSelect kind="text_encoder" family={p.family} bind:value={() => p.textEncoder ?? '', (v) => (p.textEncoder = v || null)} />
      {/snippet}
    </Field>
  {:else}
    <Field label="Noise" info="Which random numbers a seed turns into. Somnia matches ComfyUI. A1111 GPU matches A1111 / Forge on NVIDIA (and the same on any device here), A1111 CPU their CPU setting. Pick what the source image used to land close to it with its seed. Speed is the same.">
      {#snippet children()}
        <Segmented
          items={[
            { value: '', label: 'Somnia' },
            { value: 'gpu', label: 'A1111 GPU' },
            { value: 'cpu', label: 'A1111 CPU' },
          ]}
          bind:value={() => p.rng ?? '', (v) => (p.rng = (v || null) as GenParams['rng'])}
          full
        />
      {/snippet}
    </Field>
  {/if}
  <Button variant="ghost" icon="restart_alt" onclick={reset} class="reset" full>Reset to defaults</Button>
</Group>

<style>
  :global(.reset) {
    color: var(--danger) !important;
  }
</style>
