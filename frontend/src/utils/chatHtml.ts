/**
 * Assistant Markdown and fenced HTML share the DOMPurify boundary (#0345).
 * User messages remain literal text; markup never reaches v-html unsanitized.
 */
import createDOMPurify from 'dompurify'
import { Marked } from 'marked'

/**
 * Bound to the current browser/test `window`. `createDOMPurify(window)` is the
 * documented Node/jsdom-safe way to obtain a sanitizer instance; in a real
 * browser `dompurify` binds to `window` on its own, so this works in both.
 */
const DOMPurify = createDOMPurify(typeof window === 'undefined' ? undefined : window)

export type ChatHtmlSegment =
  { kind: 'text'; text: string } | { kind: 'html'; html: string }

/**
 * The only markup assistant output may keep: static text structure. Anything
 * not listed is removed, so a new browser feature cannot reintroduce a
 * resource-loading element (#0443).
 */
const ALLOWED_TAGS = [
  'a',
  'abbr',
  'b',
  'blockquote',
  'br',
  'caption',
  'code',
  'col',
  'colgroup',
  'dd',
  'del',
  'details',
  'div',
  'dl',
  'dt',
  'em',
  'h1',
  'h2',
  'h3',
  'h4',
  'h5',
  'h6',
  'hr',
  'i',
  'ins',
  'kbd',
  'li',
  'mark',
  'ol',
  'p',
  'pre',
  's',
  'small',
  'span',
  'strong',
  'sub',
  'summary',
  'sup',
  'table',
  'tbody',
  'td',
  'tfoot',
  'th',
  'thead',
  'tr',
  'u',
  'ul',
]

/**
 * No attribute here names a URL except `href`, which the hook below restricts.
 * `class` is absent so a reply cannot borrow the app's styles to imitate its UI.
 */
const ALLOWED_ATTR = [
  'href',
  'title',
  'colspan',
  'rowspan',
  'scope',
  'align',
  'start',
  'reversed',
  'open',
  'lang',
  'dir',
]

/** Links keep a click-to-navigate target only for absolute web and mail URLs. */
const SAFE_HREF = /^(?:https?:|mailto:)/i

DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  if (node.tagName !== 'A') return
  const href = node.getAttribute('href')
  if (href === null) return
  if (!SAFE_HREF.test(href.trim())) {
    node.removeAttribute('href')
    return
  }
  // A followed link sends no Referer naming the chat, and no window handle.
  node.setAttribute('rel', 'noopener noreferrer')
})

/**
 * Reduce assistant markup to static text structure: no element or attribute
 * that loads a resource, runs code, submits data or styles the page survives,
 * and ids/names are namespaced so they cannot clobber the app's DOM.
 */
export function sanitizeHtml(raw: string): string {
  return DOMPurify.sanitize(raw, {
    ALLOWED_TAGS,
    ALLOWED_ATTR,
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
    ADD_ATTR: ['rel'],
    SANITIZE_NAMED_PROPS: true,
  })
}

/**
 * Split an assistant message into alternating plain-text and sanitized-HTML
 * segments. Every ```html ... ``` block becomes one HTML segment (already
 * sanitized); all surrounding prose stays as wrapping text. A message with no
 * fences yields a single text segment.
 *
 * `streaming` is true only for the reply currently arriving. A trailing
 * ```html block with no closing fence is a half-arrived table while that is
 * true, and a finished answer whose fence the model never closed once it is
 * false — the second renders rather than disappearing (#0234).
 */
export function splitChatHtml(content: string, streaming = false): ChatHtmlSegment[] {
  const segments: ChatHtmlSegment[] = []
  const fence = /```html[ \t]*\n([\s\S]*?)\n```/g
  let last = 0
  let match: RegExpExecArray | null
  while ((match = fence.exec(content)) !== null) {
    if (match.index > last) {
      segments.push({ kind: 'text', text: content.slice(last, match.index) })
    }
    const html = sanitizeHtml(match[1])
    if (html) {
      segments.push({ kind: 'html', html })
    }
    last = fence.lastIndex
  }
  const tail = content.slice(last)
  const open = tail.indexOf('```html')
  if (open < 0) {
    if (tail.length) {
      segments.push({ kind: 'text', text: tail })
    }
    return segments.length ? segments : [{ kind: 'text', text: content }]
  }
  if (open > 0) {
    segments.push({ kind: 'text', text: tail.slice(0, open) })
  }
  if (streaming) {
    // Mid-stream this is a half-arrived block: hide it rather than showing raw
    // markup, and re-parse once the closing ``` lands.
    return segments
  }
  // The message is finished and its fence never closed. Render what is there —
  // hiding it renders the answer as nothing (#0234). A trailing partial line
  // and any model tool-call scaffolding are dropped by the sanitizer.
  const body = tail.slice(open + '```html'.length).replace(/^[ \t]*\n/, '')
  const html = sanitizeHtml(body.replace(/```\s*$/, ''))
  if (html) {
    segments.push({ kind: 'html', html })
  }
  return segments.length ? segments : [{ kind: 'text', text: content }]
}

function escapeHtml(text: string): string {
  return text.replace(
    /[&<>"']/g,
    (character) =>
      ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
      })[character]!,
  )
}

const markdown = new Marked({
  gfm: true,
  breaks: true,
  renderer: {
    // Raw HTML outside an explicit HTML fence stays literal. Markdown images
    // show their alt text without fetching an external resource (#0345).
    html: ({ text }) => escapeHtml(text),
    image: ({ text }) => escapeHtml(text),
  },
})

/** Render assistant formatting, including stored replies and streaming tables. */
export function renderChatContent(
  content: string,
  streaming = false,
  role: 'assistant' | 'user' = 'assistant',
): ChatHtmlSegment[] {
  if (role === 'user') return [{ kind: 'text', text: content }]
  return splitChatHtml(content, streaming).map((segment) => {
    if (segment.kind === 'html') return segment
    return {
      kind: 'html',
      html: sanitizeHtml(markdown.parse(segment.text, { async: false })),
    }
  })
}

/** Sanitize a source URL with the same DOMPurify boundary as chat links. */
export function sanitizeChatUrl(raw: string): string | null {
  if (typeof document === 'undefined') return null
  try {
    const url = new URL(raw)
    if (!['http:', 'https:'].includes(url.protocol)) return null
    const anchor = document.createElement('a')
    anchor.setAttribute('href', raw)
    const template = document.createElement('template')
    template.innerHTML = sanitizeHtml(anchor.outerHTML)
    return template.content.querySelector('a')?.getAttribute('href') ?? null
  } catch {
    return null
  }
}
