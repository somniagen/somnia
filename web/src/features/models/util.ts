export function fmtSize(bytes: number) {
  if (bytes >= 1e9) return (bytes / 1e9).toFixed(2) + ' GB'
  if (bytes >= 1e6) return (bytes / 1e6).toFixed(0) + ' MB'
  return (bytes / 1e3).toFixed(0) + ' KB'
}

export function fmtCount(n: number) {
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M'
  if (n >= 1e3) return (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + 'k'
  return String(n)
}

const ALLOWED = new Set(['P', 'BR', 'B', 'STRONG', 'I', 'EM', 'U', 'UL', 'OL', 'LI', 'A', 'H1', 'H2', 'H3', 'H4', 'CODE', 'PRE', 'BLOCKQUOTE', 'HR', 'SPAN', 'DIV', 'S'])

export function sanitize(html: string): string {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  const walk = (node: Element) => {
    for (const child of Array.from(node.children)) {
      if (!ALLOWED.has(child.tagName)) {
        if (['SCRIPT', 'STYLE', 'IFRAME', 'OBJECT', 'EMBED', 'FORM', 'IMG', 'VIDEO', 'SVG'].includes(child.tagName.toUpperCase())) {
          child.remove()
          continue
        }
        walk(child)
        child.replaceWith(...Array.from(child.childNodes))
        continue
      }
      for (const a of Array.from(child.attributes)) {
        if (child.tagName === 'A' && a.name === 'href' && /^https?:/i.test(a.value)) continue
        child.removeAttribute(a.name)
      }
      if (child.tagName === 'A') {
        child.setAttribute('target', '_blank')
        child.setAttribute('rel', 'noopener noreferrer')
      }
      walk(child)
    }
  }
  walk(doc.body)
  return doc.body.innerHTML
}

// civitai cdn resize, works on both original=true and width=n urls
export const thumbUrl = (url: string, w = 450) => url.replace(/\/(original=true|width=\d+)\//, `/width=${w}/`)

// civitai serves mature models on its .red domain
export const civitaiUrl = (modelId: number, versionId?: number | null, nsfw?: boolean) =>
  `https://civitai.${nsfw ? 'red' : 'com'}/models/${modelId}${versionId ? `?modelVersionId=${versionId}` : ''}`
