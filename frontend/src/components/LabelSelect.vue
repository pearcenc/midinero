<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useId, watch } from 'vue'
import { X } from '@lucide/vue'

import { useLabelsStore } from '@/stores/labels'

import type { Label } from '@/api/types'

const props = withDefaults(
  defineProps<{
    modelValue: Label | null
    placeholder?: string
  }>(),
  { placeholder: 'No label' },
)

const emit = defineEmits<{ (e: 'update:modelValue', label: Label | null): void }>()

const store = useLabelsStore()
const query = ref('')
const open = ref(false)
const field = ref<HTMLDivElement>()
const menu = ref<HTMLUListElement>()
const menuId = useId()
const activeIndex = ref<number | null>(null)

// The input shows the chosen label's name; typing filters the options.
watch(
  () => props.modelValue,
  (label) => {
    query.value = label?.name ?? ''
  },
  { immediate: true },
)

onMounted(() => {
  void store.load()
})

const trimmed = computed(() => query.value.trim())

// Unfiltered while the input still shows the current choice.
const filtering = computed(
  () => trimmed.value !== '' && trimmed.value !== props.modelValue?.name,
)

const matches = computed(() => {
  if (!filtering.value) {
    return store.labels
  }
  const t = trimmed.value.toLowerCase()
  return store.labels.filter((label) => label.name.toLowerCase().includes(t))
})

const canCreate = computed(
  () =>
    filtering.value &&
    !store.labels.some(
      (label) => label.name.toLowerCase() === trimmed.value.toLowerCase(),
    ),
)
const optionCount = computed(() => matches.value.length + Number(canCreate.value))

function positionMenu() {
  const list = menu.value
  const anchor = field.value?.getBoundingClientRect()
  if (!list || !anchor) return

  const { clientHeight, clientWidth } = document.documentElement
  const gap = 4
  const inset = 8
  const width = Math.min(anchor.width, clientWidth - 2 * inset)
  list.style.width = `${width}px`
  list.style.left = `${Math.max(inset, Math.min(anchor.left, clientWidth - width - inset))}px`

  const above = anchor.top - gap - inset
  const below = clientHeight - anchor.bottom - gap - inset
  const desiredHeight = Math.min(
    256,
    list.scrollHeight + list.offsetHeight - list.clientHeight,
  )
  const opensAbove = desiredHeight > below && above > below
  list.style.top = opensAbove ? 'auto' : `${anchor.bottom + gap}px`
  list.style.bottom = opensAbove ? `${clientHeight - anchor.top + gap}px` : 'auto'
  list.style.maxHeight = `${Math.max(0, Math.min(256, opensAbove ? above : below))}px`
}

watch(menu, (list, _, onCleanup) => {
  const anchor = field.value
  if (!list?.showPopover || !anchor) return

  // The top layer keeps the menu above scrolling and clipping containers.
  list.showPopover()
  positionMenu()
  const observer = new ResizeObserver(positionMenu)
  observer.observe(anchor)
  window.addEventListener('resize', positionMenu)
  window.addEventListener('scroll', positionMenu, true)
  onCleanup(() => {
    observer.disconnect()
    window.removeEventListener('resize', positionMenu)
    window.removeEventListener('scroll', positionMenu, true)
  })
})

watch(
  query,
  () => {
    activeIndex.value = null
    if (menu.value) menu.value.scrollTop = 0
    positionMenu()
  },
  { flush: 'post' },
)

watch(
  [matches, canCreate],
  ([options, create], [previousOptions]) => {
    const active = activeIndex.value
    if (active !== null) {
      const previous = previousOptions[active]
      const next = previous
        ? options.findIndex((option) => option.id === previous.id)
        : create
          ? options.length
          : -1
      activeIndex.value = next < 0 ? null : next
    }
    positionMenu()
  },
  { flush: 'post' },
)

function select(label: Label | null) {
  emit('update:modelValue', label)
  query.value = label?.name ?? ''
  open.value = false
  activeIndex.value = null
}

async function createNew() {
  if (!canCreate.value) return
  select(await store.ensure(trimmed.value))
}

function close() {
  open.value = false
  activeIndex.value = null
  query.value = props.modelValue?.name ?? ''
}

function onKeydown(event: KeyboardEvent) {
  if (event.isComposing) return

  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    open.value = true
    const count = optionCount.value
    if (count === 0) return

    const step = event.key === 'ArrowDown' ? 1 : -1
    const index = activeIndex.value ?? (step === 1 ? -1 : count)
    activeIndex.value = (index + step + count) % count
    void nextTick(() => {
      if (activeIndex.value !== null) {
        menu.value?.children[activeIndex.value]?.scrollIntoView({ block: 'nearest' })
      }
    })
  } else if (open.value && event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    close()
  } else if (open.value && event.key === 'Enter' && activeIndex.value !== null) {
    event.preventDefault()
    const label = matches.value[activeIndex.value]
    if (label) select(label)
    else void createNew()
  }
}
</script>

<template>
  <div class="label-select">
    <div ref="field" class="field">
      <input
        v-model="query"
        data-test="label-input"
        :placeholder="props.placeholder"
        role="combobox"
        aria-autocomplete="list"
        :aria-expanded="open"
        :aria-controls="open ? menuId : undefined"
        :aria-activedescendant="
          activeIndex === null ? undefined : `${menuId}-${activeIndex}`
        "
        @focus="open = true"
        @click="open = true"
        @input="open = true"
        @blur="close"
        @keydown="onKeydown"
      />
      <button
        v-if="props.modelValue"
        type="button"
        data-test="label-clear"
        aria-label="Clear label"
        @click="select(null)"
      >
        <X :size="12" aria-hidden="true" />
      </button>
    </div>
    <ul
      v-if="open"
      :id="menuId"
      ref="menu"
      class="mn-menu label-menu"
      data-test="label-options"
      popover="manual"
      role="listbox"
      aria-label="Labels"
      tabindex="-1"
      @mousedown.prevent
    >
      <li
        v-for="(label, index) in matches"
        :id="`${menuId}-${index}`"
        :key="label.id"
        data-test="label-option"
        role="option"
        :aria-selected="props.modelValue?.id === label.id"
        :class="{
          selected: props.modelValue?.id === label.id,
          active: index === activeIndex,
        }"
        @click.prevent="select(label)"
      >
        {{ label.name }}
      </li>
      <li
        v-if="canCreate"
        :id="`${menuId}-${matches.length}`"
        data-test="label-create"
        class="create"
        role="option"
        aria-selected="false"
        :class="{ active: activeIndex === matches.length }"
        @click.prevent="createNew"
      >
        Create “{{ trimmed }}”
      </li>
      <li v-if="optionCount === 0" class="hint" role="presentation">No labels yet</li>
    </ul>
  </div>
</template>

<style scoped>
.label-menu {
  position: fixed;
  inset: auto;
  box-sizing: border-box;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.label-menu li.active {
  outline: 1px solid var(--color-primary);
  outline-offset: -2px;
}
.field {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg);
}
.field button {
  display: inline-flex;
  border: none;
  background: transparent;
  padding: 0;
  cursor: pointer;
  color: var(--color-text-muted);
}
input {
  flex: 1;
  min-width: 120px;
  border: none;
  outline: none;
  background: transparent;
  color: var(--color-text);
}
</style>
