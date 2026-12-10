import { describe, expect, it } from 'vitest'

import type { ModelCatalog, SettingDescriptor } from '@/api/types'
import { settingChoices } from '@/utils/modelChoices'

function setting(
  name: string,
  kind: 'model' | 'effort',
  value = '',
): SettingDescriptor {
  return {
    name,
    label: name,
    group: 'ai',
    kind,
    value,
    default: '',
    help: '',
    scope: 'app',
    units: null,
    minimum: null,
    maximum: null,
    exclusive_minimum: false,
    allow_empty: true,
    empty_means: null,
    editable: true,
    write_gated: false,
  }
}

const catalog: ModelCatalog = {
  available: true,
  problem: null,
  source: 'ChatGPT model list',
  defaults: {
    chat_model: 'gpt-a',
    chat_reasoning_effort: 'low',
  },
  fallback_efforts: ['minimal', 'low', 'medium', 'high', 'xhigh'],
  models: [
    {
      id: 'gpt-a',
      display_name: 'GPT-A',
      description: null,
      efforts: ['low', 'max'],
      default_effort: 'low',
    },
    {
      id: 'gpt-b',
      display_name: 'gpt-b',
      description: null,
      efforts: [],
      default_effort: null,
    },
  ],
}

describe('settingChoices', () => {
  it('labels the empty choice with what it resolves to', () => {
    const chat = setting('chat_model', 'model')
    const settings = [chat]
    expect(settingChoices(chat, settings, catalog)?.emptyLabel).toBe('Default (gpt-a)')
    expect(
      settingChoices(chat, settings, { ...catalog, defaults: {} })?.emptyLabel,
    ).toBe('Default (none set)')
    expect(settingChoices(chat, settings, catalog)?.options).toEqual([
      { value: 'gpt-a', label: 'GPT-A (gpt-a)' },
      { value: 'gpt-b', label: 'gpt-b' },
    ])
  })

  it('keeps a stored model the list lacks, and says so', () => {
    const chat = setting('chat_model', 'model', 'gpt-x')
    const choices = settingChoices(chat, [chat], catalog)
    expect(choices?.options[0]).toEqual({
      value: 'gpt-x',
      label: 'gpt-x — not offered by this provider',
    })
  })

  it('falls back to free text with the reason when the list is unavailable', () => {
    const chat = setting('chat_model', 'model')
    const choices = settingChoices(chat, [chat], {
      ...catalog,
      available: false,
      problem: 'HTTP 401',
      models: [],
    })
    expect(choices?.unavailable).toContain('HTTP 401')
  })

  it("offers the efforts the route's model supports", () => {
    const chat = setting('chat_model', 'model')
    const effort = setting('chat_reasoning_effort', 'effort')
    const choices = settingChoices(effort, [chat, effort], catalog)
    expect(choices?.options.map((o) => o.value)).toEqual(['low', 'max'])
    expect(choices?.emptyLabel).toBe('Default (low)')
    expect(
      settingChoices(effort, [chat, effort], { ...catalog, defaults: {} })?.emptyLabel,
    ).toBe("Default (the provider's)")
    // A model whose efforts are unknown offers the efforts Codex accepts.
    const chatB = setting('chat_model', 'model', 'gpt-b')
    const chatEffort = setting('chat_reasoning_effort', 'effort', 'turbo')
    const fallback = settingChoices(chatEffort, [chatB, chatEffort], catalog)
    expect(fallback?.options.map((o) => o.value)).toEqual([
      'turbo',
      'minimal',
      'low',
      'medium',
      'high',
      'xhigh',
    ])
    expect(fallback?.options[0].label).toBe('turbo — not offered for gpt-b')
  })

  it('is not a select for any other kind, or before the list loads', () => {
    expect(
      settingChoices({ ...setting('x', 'model'), kind: 'text' }, [], catalog),
    ).toBeNull()
    expect(settingChoices(setting('chat_model', 'model'), [], null)).toBeNull()
  })
})
