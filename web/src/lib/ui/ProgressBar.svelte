<script lang="ts">
  import type { ComponentProps } from 'svelte'
  import GlowProgressBar from './GlowProgressBar.svelte'

  // the inline, non glowing progress bar (panels, lists, downloads)
  let props: Omit<ComponentProps<typeof GlowProgressBar>, 'fixed' | 'glow'> = $props()
</script>

<GlowProgressBar {...props} fixed={false} glow={false} />
