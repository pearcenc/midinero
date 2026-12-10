import { defineComponent, Fragment, h, type PropType } from 'vue'

import type { ResolvedColumn } from '@/utils/gridColumns'

/**
 * Renders a row's cells in column order: one named slot per column id, so a
 * hidden column's slot is never rendered and a moved one renders in its place.
 */
export default defineComponent({
  name: 'GridCells',
  props: {
    columns: { type: Array as PropType<ResolvedColumn[]>, required: true },
  },
  setup(props, { slots }) {
    return () =>
      props.columns.map((column) =>
        h(Fragment, { key: column.id }, slots[column.id]?.({ column }) ?? []),
      )
  },
})
