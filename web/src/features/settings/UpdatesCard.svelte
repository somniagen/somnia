<script lang="ts">
  import { api } from '$lib/api'
  import { live } from '$lib/live.svelte'
  import type { Settings } from '$lib/types'
  import { Button, Card, IconButton, InfoTip, Segmented, Spinner, toast } from '$lib/ui'

  let { mode, readonly = false, onmode }: { mode: Settings['updates']; readonly?: boolean; onmode: (m: Settings['updates']) => void } = $props()

  const u = $derived(live.update)
  const busy = $derived(live.queue.some((j) => j.status === 'queued' || j.status === 'running'))
  const working = $derived(u?.state === 'updating' || u?.state === 'restarting')
  const blockedText: Record<string, string> = {
    not_git: 'Not installed from git, download the new version to update',
    no_git: 'git is not installed',
    no_upstream: 'This branch has no upstream to update from',
    local_changes: 'Local changes, update with git yourself',
    ahead: 'Local commits, update with git yourself',
  }
  const modes = [
    { value: 'auto' as const, label: 'Automatic' },
    { value: 'notify' as const, label: 'Ask' },
    { value: 'off' as const, label: 'Off' },
  ]

  const day = (ms: number) => new Date(ms).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
  function ago(ms: number) {
    const m = Math.round((Date.now() - ms) / 60000)
    if (m < 1) return 'just now'
    if (m < 60) return `${m} min ago`
    const h = Math.round(m / 60)
    return h < 24 ? `${h} h ago` : day(ms)
  }

  async function run(label: string, fn: () => Promise<unknown>) {
    try {
      await fn()
    } catch (e) {
      toast.error(label, { description: e instanceof Error ? e.message : String(e) })
    }
  }
</script>

<Card title="Updates" icon="system_update">
  {#snippet actions()}
    <InfoTip text="Somnia checks its git branch for new versions every few hours. Updating pulls them, rebuilds what changed and restarts the server; open pages reload on their own. Automatic waits until the queue is empty." />
    <IconButton icon="refresh" label="Check now" size="sm" disabled={!u || u.state !== 'idle'} onclick={() => run('Check failed', () => api.checkUpdate())} />
  {/snippet}
  <div class="stack">
    <div class="line" data-find="version update upgrade git pull new release">
      <span class="ver">
        {#if u?.version}
          <span class="mono">{u.version}</span>
          {#if u.date}<span class="muted">{day(u.date)}</span>{/if}
        {:else}
          <span class="muted">Unknown version</span>
        {/if}
      </span>
      <span class="st">
        {#if u?.state === 'checking'}
          <Spinner size={14} label="" /><span class="muted">Checking</span>
        {:else if working}
          <Spinner size={14} label="" /><span>{u?.state === 'restarting' ? 'Restarting' : 'Installing update'}</span>
        {:else if u?.blocked && u.blocked !== 'local_changes' && u.blocked !== 'ahead'}
          <span class="muted">{blockedText[u.blocked] ?? u.blocked}</span>
        {:else if u?.behind}
          <span class="new">{u.behind} {u.behind === 1 ? 'update' : 'updates'}</span>
        {:else if u?.checkedAt}
          <span class="icon ok">check_circle</span><span class="muted">Up to date, {ago(u.checkedAt)}</span>
        {/if}
      </span>
    </div>

    {#if u?.behind && !working}
      <ul class="commits">
        {#each u.commits.slice(0, 8) as c (c.sha)}
          <li><span class="subj">{c.subject}</span><span class="muted">{day(c.date)}</span></li>
        {/each}
        {#if u.behind > 8}<li class="muted">and {u.behind - 8} more</li>{/if}
      </ul>
      {#if u.blocked}
        <div class="muted">{blockedText[u.blocked] ?? u.blocked}</div>
      {:else}
        <div class="line">
          <span class="muted">{busy ? 'Waits for the queue to finish' : 'Takes a minute, generation pauses meanwhile'}</span>
          <Button variant="primary" icon="system_update" disabled={busy} onclick={() => run('Update failed', () => api.applyUpdate())}>Update and restart</Button>
        </div>
      {/if}
    {/if}

    {#if u?.error}<div class="err">{u.error}</div>{/if}

    <div class="line" data-find="automatic updates auto update notify">
      <span>Install updates</span>
      <Segmented items={modes} value={mode} disabled={readonly} onchange={(m) => onmode(m)} />
    </div>
  </div>
</Card>

<style>
  .stack {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }
  .line {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-3);
    min-height: 34px;
    flex-wrap: wrap;
  }
  .ver,
  .st {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
  }
  .mono {
    font-family: var(--font-mono);
  }
  .muted {
    color: var(--text-muted);
    font-size: var(--fs-sm);
  }
  .new {
    font-weight: 600;
  }
  .ok {
    font-size: 18px;
    color: var(--success);
  }
  .commits {
    margin: 0;
    padding: var(--sp-2) var(--sp-3);
    list-style: none;
    display: flex;
    flex-direction: column;
    gap: 6px;
    border: 1px solid var(--hairline);
    border-radius: var(--r-md);
    background: var(--surface-1);
  }
  .commits li {
    display: flex;
    justify-content: space-between;
    gap: var(--sp-3);
    font-size: var(--fs-sm);
  }
  .subj {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .commits .muted {
    flex: none;
    font-size: var(--fs-xs);
  }
  .err {
    color: var(--danger);
    font-size: var(--fs-xs);
    font-family: var(--font-mono);
    overflow-wrap: anywhere;
  }
</style>
