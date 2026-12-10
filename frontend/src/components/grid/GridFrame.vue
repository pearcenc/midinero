<script setup lang="ts">
import GridColumnChooser from '@/components/grid/GridColumnChooser.vue'
import type { GridColumns } from '@/components/grid/useGridColumns'

/**
 * Wraps a grid whose scroll container is its own frame, so the column chooser
 * can sit at the top-right corner outside the horizontal scroll (#0439).
 */
defineProps<{ grid: GridColumns }>()
</script>

<template>
  <div class="mn-grid-frame">
    <slot />
    <GridColumnChooser :grid="grid" />
  </div>
</template>
