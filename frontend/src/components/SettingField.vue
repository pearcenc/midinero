<script setup lang="ts">
/**
 * One runtime-editable setting, rendered from the descriptor the server sends
 * (#0198). Nothing about a setting is hardcoded here — the label, help, units,
 * default, bounds and whether clearing it is meaningful all arrive with the
 * value, so adding a setting to the backend registry adds a working control.
 *
 * The bounds are re-checked before the save is emitted, so the UI cannot submit
 * a value the server would reject (#0201). That is a courtesy, not the
 * protection: the server validates every write regardless of what this sends.
 */
import { computed, ref, watch } from 'vue'

import type { SettingChoices, SettingDescriptor, SettingValue } from '@/api/types'
import { READ_ONLY_TITLE } from '@/utils/readOnly'

const props = defineProps<{
  setting: SettingDescriptor
  saving: boolean
  /** For a `model`/`effort` setting: what its select offers (#0330). */
  choices?: SettingChoices | null
}>()

/** A select when the choices are known; free text when they are not. */
const asSelect = computed(() => !!props.choices && props.choices.unavailable === null)

const emit = defineEmits<{ save: [name: string, value: SettingValue] }>()

/**
 * The zone list the browser itself knows. Offering a picker rather than a free
 * text box is what makes "a valid IANA zone" the normal case instead of the
 * lucky one; the server still rejects a name that is not real (#0199).
 */
const timezones = computed<string[]>(() => {
  const supported = (
    Intl as unknown as { supportedValuesOf?: (key: string) => string[] }
  ).supportedValuesOf
  const zones = supported ? supported('timeZone') : []
  const current = String(props.setting.value)
  return zones.includes(current) ? zones : [current, ...zones]
})

const draft = ref<string | number>(String(props.setting.value))
const checked = ref<boolean>(props.setting.value === true)
const localError = ref<string | null>(null)

// The descriptor is replaced wholesale by every save's response — and by the
// re-read after a *refused* save, which returns the same value it had before —
// so the draft follows the descriptor's identity, not its value. Watching the
// value alone would leave a rejected edit sitting in the box as if it had stuck.
watch(
  () => props.setting,
  (setting) => {
    draft.value = String(setting.value)
    checked.value = setting.value === true
    localError.value = null
  },
)

const isNumeric = computed(() =>
  ['integer', 'decimal', 'seconds'].includes(props.setting.kind),
)

/** "1800 seconds" / "empty" / "on" — the whole hint, units included. */
const defaultLabel = computed(() => {
  const value = props.setting.default
  if (props.setting.kind === 'boolean') return value ? 'on' : 'off'
  if (value === '') return 'empty'
  return props.setting.units ? `${value} ${props.setting.units}` : String(value)
})

/** Mirrors the server's bounds. Returns a message, or null when acceptable. */
function validate(raw: string): string | null {
  const s = props.setting
  if (isNumeric.value) {
    const value = Number(raw)
    if (raw.trim() === '' || Number.isNaN(value)) return 'must be a number'
    if (s.kind === 'integer' && !Number.isInteger(value))
      return 'must be a whole number'
    if (s.minimum !== null) {
      const min = Number(s.minimum)
      if (s.exclusive_minimum && value <= min) return `must be greater than ${min}`
      if (!s.exclusive_minimum && value < min) return `must be at least ${min}`
    }
    if (s.maximum !== null && value > Number(s.maximum))
      return `must be at most ${Number(s.maximum)}`
    return null
  }
  const text = raw.trim()
  if (!text) return s.allow_empty ? null : 'must not be empty'
  return null
}

function commit(): void {
  if (!props.setting.editable) return
  // Vue coerces a `type="number"` v-model to a number, so normalize back to the
  // one shape the bounds and the payload are written against.
  const raw = String(draft.value ?? '')
  if (raw === String(props.setting.value)) return
  const problem = validate(raw)
  localError.value = problem
  if (problem) return
  emit('save', props.setting.name, raw.trim())
}

function toggle(value: boolean): void {
  if (!props.setting.editable) return
  checked.value = value
  emit('save', props.setting.name, value)
}
</script>

<template>
  <div class="setting-field" :data-test="`setting-${setting.name}`">
    <div class="setting-head">
      <label class="setting-label" :for="`setting-input-${setting.name}`">
        {{ setting.label }}
      </label>
      <span class="setting-default" :data-test="`setting-default-${setting.name}`">
        default: {{ defaultLabel }}
      </span>
    </div>

    <label v-if="setting.kind === 'boolean'" class="setting-toggle">
      <input
        :id="`setting-input-${setting.name}`"
        type="checkbox"
        :checked="checked"
        :disabled="!setting.editable || saving"
        :title="
          setting.editable ? undefined : (setting.disabled_reason ?? READ_ONLY_TITLE)
        "
        :data-test="`setting-input-${setting.name}`"
        @change="toggle(($event.target as HTMLInputElement).checked)"
      />
      <span>{{ checked ? 'On' : 'Off' }}</span>
    </label>

    <select
      v-else-if="setting.kind === 'timezone'"
      :id="`setting-input-${setting.name}`"
      v-model="draft"
      class="mn-input"
      :disabled="!setting.editable || saving"
      :title="
        setting.editable ? undefined : (setting.disabled_reason ?? READ_ONLY_TITLE)
      "
      :data-test="`setting-input-${setting.name}`"
      @change="commit"
    >
      <option v-for="zone in timezones" :key="zone" :value="zone">{{ zone }}</option>
    </select>

    <select
      v-else-if="asSelect && choices"
      :id="`setting-input-${setting.name}`"
      v-model="draft"
      class="mn-input"
      :disabled="!setting.editable || saving"
      :title="
        setting.editable ? undefined : (setting.disabled_reason ?? READ_ONLY_TITLE)
      "
      :data-test="`setting-input-${setting.name}`"
      @change="commit"
    >
      <option value="">{{ choices.emptyLabel }}</option>
      <option
        v-for="option in choices.options"
        :key="option.value"
        :value="option.value"
      >
        {{ option.label }}
      </option>
    </select>

    <input
      v-else
      :id="`setting-input-${setting.name}`"
      v-model="draft"
      class="mn-input"
      :type="isNumeric ? 'number' : 'text'"
      :step="setting.kind === 'integer' ? 1 : 'any'"
      :min="setting.minimum ?? undefined"
      :max="setting.maximum ?? undefined"
      :disabled="!setting.editable || saving"
      :title="
        setting.editable ? undefined : (setting.disabled_reason ?? READ_ONLY_TITLE)
      "
      :placeholder="setting.empty_means ?? ''"
      :data-test="`setting-input-${setting.name}`"
      @blur="commit"
      @keyup.enter="commit"
    />

    <p class="setting-help">
      {{ setting.help }}
      <template v-if="setting.empty_means && !asSelect">
        Leave empty to {{ setting.empty_means.toLowerCase() }}.
      </template>
    </p>
    <p
      v-if="setting.scope === 'file'"
      class="setting-help muted"
      :data-test="`setting-scope-${setting.name}`"
    >
      Applies only to the open database file.
    </p>
    <p
      v-if="choices?.unavailable"
      class="setting-help muted"
      :data-test="`setting-unavailable-${setting.name}`"
    >
      {{ choices.unavailable }}
    </p>
    <p
      v-if="localError"
      class="setting-error"
      :data-test="`setting-error-${setting.name}`"
    >
      {{ setting.label }} {{ localError }}
    </p>
    <p
      v-else-if="!setting.editable"
      class="setting-help muted"
      :data-test="`setting-locked-${setting.name}`"
    >
      {{ setting.disabled_reason ?? 'Changing this setting needs write access.' }}
    </p>
  </div>
</template>

<style scoped>
.setting-field {
  display: grid;
  gap: 5px;
  padding: 10px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}
.setting-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}
.setting-label {
  font-weight: 600;
  font-size: 13px;
}
.setting-default {
  color: var(--color-text-muted);
  font-size: 11px;
  white-space: nowrap;
}
.setting-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.setting-help {
  margin: 0;
  color: var(--color-text-muted);
  font-size: 12px;
}
.setting-error {
  margin: 0;
  color: var(--color-danger);
  font-size: 12px;
}
</style>
