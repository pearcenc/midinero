<script setup lang="ts">
defineProps<{
  name: string
  color: string
}>()
</script>

<template>
  <span class="label-pill" :style="{ color, borderColor: color }" :title="name">{{
    name
  }}</span>
</template>

<style scoped>
.label-pill {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 0 6px;
  font-size: 11px;
  line-height: 16px;
  border-radius: 999px;
  border: 1px solid currentColor;
  background: transparent;
}
</style>
