// phone browsers discard background tabs and reload them on return, this puts inner scrollers back where they were
const KEY = 'somnia.scroll'
const saved: Record<string, number> = read()
const mounted = new Map<string, HTMLElement>()

function read(): Record<string, number> {
  try {
    return JSON.parse(sessionStorage.getItem(KEY) ?? '{}') ?? {}
  } catch {
    return {}
  }
}

function save() {
  const out: Record<string, number> = {}
  for (const [k, el] of mounted) out[k] = el.scrollTop
  try {
    sessionStorage.setItem(KEY, JSON.stringify(out))
  } catch {}
}

addEventListener('pagehide', save)
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') save()
})

export function keepScroll(el: HTMLElement, name: string) {
  mounted.set(name, el)
  const want = saved[name]
  let stop = false
  // the position is used once, a view that remounts before it got there tries again
  const done = () => {
    stop = true
    delete saved[name]
  }
  const cancel = done
  if (want) {
    // content arrives and reflows after mount (gallery pages, params), keep at it until the position holds or the user scrolls
    const t0 = performance.now()
    let held = 0
    const tick = () => {
      if (stop) return
      const now = performance.now()
      if (Math.abs(el.scrollTop - want) > 1) {
        el.scrollTop = want
        held = 0
      } else if (!held) held = now
      if ((held && now - held > 800) || now - t0 > 6000) done()
      else setTimeout(tick, 50)
    }
    el.addEventListener('wheel', cancel, { once: true, passive: true })
    el.addEventListener('touchstart', cancel, { once: true, passive: true })
    setTimeout(tick)
  }
  return {
    destroy() {
      stop = true
      el.removeEventListener('wheel', cancel)
      el.removeEventListener('touchstart', cancel)
      if (mounted.get(name) === el) mounted.delete(name)
    },
  }
}
