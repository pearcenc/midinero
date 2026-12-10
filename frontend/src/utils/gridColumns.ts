/**
 * The shared column model behind every data grid (#0435, #0436).
 *
 * A grid declares its columns once. Its header, its rows and its CSS track list
 * are all derived from that list plus an optional saved layout, through the
 * pure functions here, so header and rows cannot drift apart.
 */

/** Which edge a fixed column is pinned to. Fixed columns never move or hide. */
export type FixedEdge = 'start' | 'end'

export interface GridColumnDef {
  /** Stable id; saved layouts refer to columns by it. */
  id: string
  /** Header text, also the column's name in the chooser. */
  label: string
  /**
   * Default width in px. For a flexible column this is the floor of its track
   * (`minmax(width, flex fr)`), so it shares any spare space above it.
   */
  width: number
  /** The narrowest a user may resize the column to, in px. */
  minWidth: number
  /** fr share of a flexible column. Absent means a fixed-width track. */
  flex?: number
  /** Upper bound of a flexible column's default track, in px. */
  maxWidth?: number
  /** Cell alignment. Defaults to start. */
  align?: 'start' | 'end' | 'center'
  /** Pinned to this edge: never hidden, moved or resized. */
  fixed?: FixedEdge
  /** Movable and resizable, but never hidden (a row's actions, #0439). */
  alwaysShown?: boolean
  /** Hide the header text visually but keep it for screen readers. */
  srOnlyLabel?: boolean
}

/** A saved arrangement. Every part is optional and may name stale ids. */
export interface GridLayout {
  order?: string[]
  hidden?: string[]
  widths?: Record<string, number>
}

export interface ResolvedColumn extends GridColumnDef {
  /** The CSS track for this column. */
  track: string
  /** The column's narrowest size in px under this layout. */
  floor: number
  /** True when the layout gives this column an explicit width. */
  resized: boolean
}

/** The widest any column may be set to, in px. The backend clamps to the same. */
export const MAX_COLUMN_WIDTH = 2000

export function clampWidth(def: GridColumnDef, width: number): number {
  const rounded = Math.round(width)
  return Math.min(MAX_COLUMN_WIDTH, Math.max(def.minWidth, rounded))
}

function defaultTrack(def: GridColumnDef): string {
  if (def.flex === undefined) return `${def.width}px`
  const max = def.maxWidth !== undefined ? `${def.maxWidth}px` : `${def.flex}fr`
  return `minmax(${def.width}px, ${max})`
}

/**
 * The non-fixed column ids in display order: the layout's order with unknown,
 * fixed and duplicate ids dropped, then any known column the layout omits
 * placed back after its nearest default-order predecessor.
 */
export function columnOrder(defs: GridColumnDef[], order?: string[]): string[] {
  const movable = defs.filter((d) => !d.fixed).map((d) => d.id)
  const known = new Set(movable)
  const out: string[] = []
  for (const id of order ?? []) {
    if (known.has(id) && !out.includes(id)) out.push(id)
  }
  movable.forEach((id, index) => {
    if (out.includes(id)) return
    let at = 0
    for (let j = index - 1; j >= 0; j--) {
      const prev = out.indexOf(movable[j])
      if (prev >= 0) {
        at = prev + 1
        break
      }
    }
    out.splice(at, 0, id)
  })
  return out
}

/**
 * Resolve the visible columns, in display order, with their tracks.
 *
 * Unknown ids anywhere in the layout are ignored. Fixed columns keep their
 * edge whatever the layout says, and an always-shown column is never hidden.
 * If the layout would hide every movable column, its hidden list is ignored
 * so the grid never renders empty.
 */
export function resolveColumns(
  defs: GridColumnDef[],
  layout?: GridLayout | null,
): ResolvedColumn[] {
  const byId = new Map(defs.map((d) => [d.id, d]))
  const order = columnOrder(defs, layout?.order)
  let hidden = new Set(
    (layout?.hidden ?? []).filter(
      (id) => byId.has(id) && !byId.get(id)!.fixed && !byId.get(id)!.alwaysShown,
    ),
  )
  if (order.every((id) => hidden.has(id))) hidden = new Set()

  const resolve = (def: GridColumnDef): ResolvedColumn => {
    const saved = def.fixed ? undefined : layout?.widths?.[def.id]
    if (typeof saved === 'number' && Number.isFinite(saved)) {
      const width = clampWidth(def, saved)
      return { ...def, track: `${width}px`, floor: width, resized: true }
    }
    return { ...def, track: defaultTrack(def), floor: def.width, resized: false }
  }

  return [
    ...defs.filter((d) => d.fixed === 'start'),
    ...order.filter((id) => !hidden.has(id)).map((id) => byId.get(id)!),
    ...defs.filter((d) => d.fixed === 'end'),
  ].map(resolve)
}

export function trackList(columns: ResolvedColumn[]): string {
  return columns.map((c) => c.track).join(' ')
}

export interface GridBox {
  /** Column gap between tracks, in px. */
  gap: number
  /** The row's horizontal padding, both sides together, in px. */
  padding: number
  /** A floor for the whole grid's width, in px. */
  minTotal?: number
}

/**
 * The narrowest the grid may be drawn before it scrolls sideways: every
 * column at its floor, plus gaps and padding. Wider than the frame means the
 * frame scrolls; narrower means flexible columns share the spare space.
 */
export function gridMinWidth(columns: ResolvedColumn[], box: GridBox): number {
  const tracks = columns.reduce((sum, c) => sum + c.floor, 0)
  const gaps = Math.max(0, columns.length - 1) * box.gap
  return Math.max(tracks + gaps + box.padding, box.minTotal ?? 0)
}
