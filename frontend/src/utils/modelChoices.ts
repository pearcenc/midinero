/**
 * What the model and effort selects offer, worked out from the provider's model
 * list and the stored routes (#0330). Pure, so the select's honest edges — the
 * labelled empty choice, a stored value the list lacks, the free-text fallback —
 * are tested here rather than through a mounted page.
 */
import type { ModelCatalog, SettingChoices, SettingDescriptor } from '@/api/types'

/** Each effort setting and the model setting whose route it belongs to. */
const ROUTE_MODEL: Record<string, string> = {
  chat_reasoning_effort: 'chat_model',
}

function stored(settings: SettingDescriptor[], name: string): string {
  const setting = settings.find((s) => s.name === name)
  return setting ? String(setting.value) : ''
}

/** The model a route sends: its own, else its default. */
export function effectiveModel(
  settings: SettingDescriptor[],
  catalog: ModelCatalog,
  modelSetting: string,
): string {
  return stored(settings, modelSetting) || catalog.defaults[modelSetting] || ''
}

function modelChoices(
  setting: SettingDescriptor,
  catalog: ModelCatalog,
): SettingChoices {
  const value = String(setting.value)
  if (!catalog.available) {
    return {
      emptyLabel: '',
      options: [],
      unavailable: `The model list could not be fetched (${catalog.problem ?? 'unknown reason'}); type a model name instead.`,
    }
  }
  const emptyLabel = `Default (${catalog.defaults[setting.name] ?? 'none set'})`
  const options = catalog.models.map((model) => ({
    value: model.id,
    label:
      model.display_name === model.id
        ? model.id
        : `${model.display_name} (${model.id})`,
  }))
  if (value && !catalog.models.some((model) => model.id === value)) {
    options.unshift({ value, label: `${value} — not offered by this provider` })
  }
  return { emptyLabel, options, unavailable: null }
}

function effortChoices(
  setting: SettingDescriptor,
  settings: SettingDescriptor[],
  catalog: ModelCatalog,
): SettingChoices {
  const value = String(setting.value)
  const model = effectiveModel(
    settings,
    catalog,
    ROUTE_MODEL[setting.name] ?? 'chat_model',
  )
  const listed = catalog.models.find((option) => option.id === model)?.efforts ?? []
  const efforts = listed.length ? listed : catalog.fallback_efforts
  const options = efforts.map((effort) => ({ value: effort, label: effort }))
  if (value && !efforts.includes(value)) {
    options.unshift({
      value,
      label: `${value} — not offered for ${model || 'this model'}`,
    })
  }
  return {
    emptyLabel: `Default (${catalog.defaults[setting.name] ?? "the provider's"})`,
    options,
    unavailable: null,
  }
}

/**
 * The choices for one setting, or `null` for a setting that is not a select
 * (or while the list is still loading, when the field stays free text).
 */
export function settingChoices(
  setting: SettingDescriptor,
  settings: SettingDescriptor[],
  catalog: ModelCatalog | null,
): SettingChoices | null {
  if (!catalog) return null
  if (setting.kind === 'model') return modelChoices(setting, catalog)
  if (setting.kind === 'effort') return effortChoices(setting, settings, catalog)
  return null
}
