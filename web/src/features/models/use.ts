import { session } from '$lib/session.svelte'
import type { LocalModel } from '$lib/types'
import { toast } from '$lib/ui'
import { modelDefaults } from './defaults.svelte'
import { models } from './store.svelte'

// puts a local checkpoint or lora into the generate session, switching family when it has one
export function useModel(m: LocalModel) {
  if (m.family && m.family !== session.family && session.byFamily[m.family]) session.setFamily(m.family)
  if (m.kind === 'checkpoint') {
    const prev = session.params?.model
    session.update({ model: m.id })
    modelDefaults.apply(m.id)
    toast.success('Model selected', { description: m.name, action: prev ? { label: 'Undo', run: () => session.update({ model: prev }) } : undefined })
  } else if (m.kind === 'lora') {
    if (session.params?.loras.some((l) => l.id === m.id)) return toast.info('Already in the LoRA stack')
    session.addLora(m.id, modelDefaults.weight(m.id))
    models.touch(m.id)
    toast.success('LoRA added', { description: m.name, action: { label: 'Undo', run: () => session.removeLora(m.id) } })
  }
}

export const usable = (m: LocalModel) => m.kind === 'checkpoint' || m.kind === 'lora'
