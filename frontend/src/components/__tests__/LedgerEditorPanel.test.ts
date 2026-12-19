import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import LedgerEditorPanel from '@/components/LedgerEditorPanel.vue'
import { createLabel, listLabels } from '@/api/recurring'
import type { Account, LedgerEntry } from '@/api/types'

vi.mock('@/api/recurring', () => ({
  listLabels: vi.fn(),
  createLabel: vi.fn(),
}))

const utilities = {
  id: 3,
  name: 'Utilities',
  color: '#112233',
  spending_visible: true,
  usage: 1,
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.mocked(listLabels).mockResolvedValue([utilities])
})

const accounts: Account[] = [
  {
    id: 1,
    name: 'Checking',
    kind: 'checking',
    institution_name: null,
    opening_balance: '0',
    current_balance: '0',
    statement_close_day: null,
    payment_due_day: null,
    statement_balance: null,
    statement_balance_asof: null,
    credit_limit: null,
    interest_rate: null,
  },
  {
    id: 2,
    name: 'Savings',
    kind: 'savings',
    institution_name: null,
    opening_balance: '0',
    current_balance: '0',
    statement_close_day: null,
    payment_due_day: null,
    statement_balance: null,
    statement_balance_asof: null,
    credit_limit: null,
    interest_rate: null,
  },
  {
    id: 3,
    name: 'Credit',
    kind: 'credit',
    institution_name: null,
    opening_balance: '0',
    current_balance: '0',
    statement_close_day: null,
    payment_due_day: null,
    statement_balance: null,
    statement_balance_asof: null,
    credit_limit: null,
    interest_rate: null,
  },
]

const entry = (overrides: Partial<LedgerEntry> = {}): LedgerEntry => ({
  id: 7,
  date: '2026-01-01',
  amount: '-9.00',
  kind: 'withdrawal',
  payee: 'Edited Payee',
  memo: 'note',
  check_num: '12',
  source: 'manual',
  status: 'manual',
  match_state: 'no_match',
  running_balance: '-9.00',
  ...overrides,
})

const importedEdited = entry({
  source: 'imported',
  status: 'imported_edited',
  match_state: 'can_match',
  original_amount: '-5.00',
  original_date: '2026-01-01',
  original_payee: 'Original',
})

const transferLeg = entry({
  amount: '-100.00',
  kind: 'transfer',
  payee: 'Transfer',
  check_num: null,
  transfer: {
    id: 3,
    from_entry_id: 7,
    to_entry_id: 8,
    from_account_id: 1,
    to_account_id: 2,
  },
})

const mountPanel = (props: {
  entry?: LedgerEntry | null
  accountId?: number
  accounts?: Account[]
}) =>
  mount(LedgerEditorPanel, {
    props: {
      entry: props.entry ?? null,
      accountId: props.accountId ?? 1,
      accounts: props.accounts ?? accounts,
    },
  })

describe('LedgerEditorPanel', () => {
  it('defaults a new transaction to the Withdrawal tab with an unsigned amount', () => {
    const wrapper = mountPanel({})
    expect(wrapper.find('[data-test="tab-withdrawal"]').classes()).toContain('active')
    expect(wrapper.find('[data-test="field-payee"]').exists()).toBe(true)
    const save = wrapper.find('[data-test="save"]')
    expect(save.attributes('data-mode')).toBe('create')
    expect(wrapper.find('[data-test="override-warning"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="delete"]').exists()).toBe(false)
  })

  it('switches tabs between Withdrawal, Deposit and Transfer', async () => {
    const wrapper = mountPanel({})
    await wrapper.find('[data-test="tab-deposit"]').trigger('click')
    expect(wrapper.find('[data-test="tab-deposit"]').classes()).toContain('active')
    // Deposit shows the payee/memo form, not the transfer account selects.
    expect(wrapper.find('[data-test="field-transfer-to"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="field-payee"]').exists()).toBe(true)

    await wrapper.find('[data-test="tab-transfer"]').trigger('click')
    expect(wrapper.find('[data-test="tab-transfer"]').classes()).toContain('active')
    expect(wrapper.find('[data-test="field-transfer-from"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="field-transfer-to"]').exists()).toBe(true)
  })

  it('populates fields from a clicked (imported_edited) entry as unsigned', () => {
    const wrapper = mountPanel({ entry: importedEdited })
    expect(wrapper.find('[data-test="field-payee"]').element).toHaveProperty(
      'value',
      'Edited Payee',
    )
    // The kinded editor shows the magnitude, never the sign the user must type.
    expect(wrapper.find('[data-test="field-amount"]').element).toHaveProperty(
      'value',
      '9',
    )
    expect(wrapper.find('[data-test="tab-withdrawal"]').classes()).toContain('active')
    expect(wrapper.find('[data-test="override-warning"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="save"]').attributes('data-mode')).toBe('edit')
  })

  it('submits the form payload with the unsigned amount and kind', async () => {
    const wrapper = mountPanel({})
    await wrapper.find('[data-test="field-date"]').setValue('2026-02-01')
    await wrapper.find('[data-test="field-amount"]').setValue('12.34')
    await wrapper.find('[data-test="field-payee"]').setValue('Grocery')
    await wrapper.find('[data-test="save"]').trigger('submit')

    const payload = wrapper.emitted('submit')?.[0]?.[0] as {
      amount: string
      payee: string
      kind: string
    }
    expect(payload.amount).toBe('12.34')
    expect(payload.payee).toBe('Grocery')
    expect(payload.kind).toBe('withdrawal')
  })

  it('submits a Deposit with its kind and unsigned amount', async () => {
    const wrapper = mountPanel({})
    await wrapper.find('[data-test="tab-deposit"]').trigger('click')
    await wrapper.find('[data-test="field-amount"]').setValue('300.00')
    await wrapper.find('[data-test="field-payee"]').setValue('Paycheck')
    await wrapper.find('[data-test="save"]').trigger('submit')
    const payload = wrapper.emitted('submit')?.[0]?.[0] as {
      kind: string
      amount: string
    }
    expect(payload.kind).toBe('deposit')
    // The number input drops trailing zeros (jsdom parses 300.00 → 300).
    expect(payload.amount).toBe('300')
  })

  it('submits a Transfer with From fixed and the selected To account', async () => {
    const wrapper = mountPanel({ accountId: 1 })
    await wrapper.find('[data-test="tab-transfer"]').trigger('click')
    await wrapper.find('[data-test="field-amount"]').setValue('100.00')
    await wrapper.find('[data-test="field-transfer-to"]').setValue('2')
    await wrapper.find('[data-test="save"]').trigger('submit')
    const payload = wrapper.emitted('submit')?.[0]?.[0] as {
      kind: string
      amount: string
      to_account_id: number | null
      payee?: string | null
      check_num?: string | null
    }
    expect(payload.kind).toBe('transfer')
    expect(payload.amount).toBe('100')
    expect(payload.to_account_id).toBe(2)
    // A transfer carries no manually-typed payee/check number.
    expect(payload.payee ?? null).toBeNull()
    expect(payload.check_num).toBeNull()
  })

  it('editing a transfer leg keeps From/To fixed and re-submits the Transfer', async () => {
    const wrapper = mountPanel({ entry: transferLeg, accountId: 1 })
    expect(wrapper.find('[data-test="tab-transfer"]').classes()).toContain('active')
    const from = wrapper.find('[data-test="field-transfer-from"]')
      .element as HTMLSelectElement
    expect(from.disabled).toBe(true)
    // From is fixed to the transfer's own From account, even though the edited
    // leg could be the To-side row on a different account view.
    expect(from.value).toBe('1')
    const to = wrapper.find('[data-test="field-transfer-to"]')
      .element as HTMLSelectElement
    expect(to.disabled).toBe(true)
    expect(to.value).toBe('2')
    expect(wrapper.find('[data-test="field-amount"]').element).toHaveProperty(
      'value',
      '100',
    )
  })

  it.each([
    {
      transfer: transferLeg.transfer,
      expected: { memo: 'Updated memo', kind: 'transfer' },
    },
    { transfer: null, expected: { memo: 'Updated memo' } },
  ])(
    'patches a transfer memo with the appropriate paired marker',
    async ({ transfer, expected }) => {
      const wrapper = mountPanel({ entry: { ...transferLeg, transfer } })
      await wrapper.get('[data-test="tab-withdrawal"]').trigger('click')
      await wrapper.get('[data-test="field-memo"]').setValue('Updated memo')
      await wrapper.get('[data-test="tab-transfer"]').trigger('click')
      await wrapper.get('form').trigger('submit')
      expect(wrapper.emitted('submit')?.at(-1)?.[1]).toEqual(expected)
    },
  )

  it('changes a paired transfer label without sending its kind or financial fields', async () => {
    const wrapper = mountPanel({
      entry: { ...transferLeg, label_id: utilities.id, label: utilities },
    })
    await wrapper.get('[data-test="label-clear"]').trigger('click')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.emitted('submit')?.at(-1)?.[1]).toEqual({ label_id: null })
  })

  it.each([
    { amount: '-10.00', revised: '-15.25' },
    { amount: '10.00', revised: '15.25' },
  ])(
    'preserves the inferred direction of a legacy manual amount',
    async ({ amount, revised }) => {
      const wrapper = mountPanel({ entry: entry({ kind: 'manual', amount }) })
      await wrapper.get('[data-test="field-amount"]').setValue('15.25')
      await wrapper.get('form').trigger('submit')
      expect(wrapper.emitted('submit')?.at(-1)?.[1]).toEqual({ amount: revised })
    },
  )

  it('emits delete for an existing entry', () => {
    const wrapper = mountPanel({ entry: importedEdited })
    wrapper.find('[data-test="delete"]').trigger('click')
    expect(wrapper.emitted('delete')?.[0]?.[0]).toBe(7)
  })

  it('applies native constraint-validation attributes on the unsigned amount', () => {
    const wrapper = mountPanel({})
    const amount = wrapper.find('[data-test="field-amount"]')
      .element as HTMLInputElement
    expect(amount.getAttribute('type')).toBe('number')
    expect(amount.getAttribute('step')).toBe('0.01')
    expect(amount.hasAttribute('required')).toBe(true)
    // The kinded editor is unsigned — a positive magnitude floor is enforced.
    expect(amount.getAttribute('min')).toBe('0.01')

    const date = wrapper.find('[data-test="field-date"]').element as HTMLInputElement
    expect(date.getAttribute('type')).toBe('date')
    expect(date.hasAttribute('required')).toBe(true)

    const memo = wrapper.find('[data-test="field-memo"]').element as HTMLInputElement
    expect(memo.hasAttribute('required')).toBe(false)
  })

  it('places the action row in the field grid, with nothing scrolling or clipped', () => {
    const wrapper = mountPanel({})
    const form = wrapper.find('[data-test="editor"]').element as HTMLElement
    // Save/Delete/Cancel are reachable because the pane is sized by its
    // content: no inline overflow, no fixed height, no inner scroller anywhere
    // (jsdom does no real layout, so the guard is structural — it checks that
    // nothing re-introduces the clipping the scrollers used to need).
    expect(form.style.overflow).toBe('')
    const grid = wrapper.find('.form-columns')
    const gridEl = grid.element as HTMLElement
    expect(gridEl.style.overflow).toBe('')
    expect(gridEl.style.minHeight).toBe('')
    // The actions are a cell of the grid itself — that is what lets the named
    // areas put them in column one, level with Amount — and the variant class
    // selects the area map that does it.
    expect(gridEl.className).toContain('entry')
    expect(grid.find('.actions').find('[data-test="save"]').exists()).toBe(true)
  })

  it('lays the transfer tab out with its own area map', async () => {
    const wrapper = mountPanel({})
    await wrapper.find('[data-test="tab-transfer"]').trigger('click')
    const grid = wrapper.find('.form-columns')
    expect((grid.element as HTMLElement).className).toContain('transfer')
    expect(grid.find('.actions').find('[data-test="save"]').exists()).toBe(true)
  })

  it('shows the override warning above the fields without displacing the actions', () => {
    const wrapper = mountPanel({ entry: importedEdited })
    const warning = wrapper.find('[data-test="override-warning"]')
    expect(warning.exists()).toBe(true)
    // The warning grows the pane rather than pushing the action row out of it.
    expect(wrapper.find('.form-columns .actions').exists()).toBe(true)
    expect(wrapper.find('[data-test="save"]').exists()).toBe(true)
  })

  it('keeps the Save button reachable in the DOM on the taller Transfer tab', async () => {
    const wrapper = mountPanel({})
    await wrapper.find('[data-test="tab-transfer"]').trigger('click')
    expect(wrapper.find('[data-test="tab-transfer"]').classes()).toContain('active')
    // Transfer renders the denser From/To select column set — the action row
    // (and its Save button) must still be present after switching.
    expect(wrapper.find('[data-test="field-transfer-from"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="field-transfer-to"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="save"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="save"]').attributes('data-mode')).toBe('create')
  })
})

it('assigns and clears its single label', async () => {
  const wrapper = mount(LedgerEditorPanel, {
    props: { entry: entry({ label_id: 3, label: utilities }), accountId: 1, accounts },
  })
  await flushPromises()
  const input = wrapper.get('[data-test="label-input"]')
  expect((input.element as HTMLInputElement).value).toBe('Utilities')

  await wrapper.get('[data-test="label-clear"]').trigger('click')
  await wrapper.get('form').trigger('submit')
  expect(wrapper.emitted('submit')?.at(-1)?.[0]).toMatchObject({ label_id: null })

  await input.trigger('focus')
  await wrapper.get('[data-test="label-option"]').trigger('click')
  await wrapper.get('form').trigger('submit')
  expect(wrapper.emitted('submit')?.at(-1)?.[0]).toMatchObject({ label_id: 3 })
})

it('creates a new label from the editor and submits its id', async () => {
  vi.mocked(createLabel).mockResolvedValue({
    id: 9,
    name: 'Pets',
    color: '#445566',
    spending_visible: true,
  })
  const wrapper = mount(LedgerEditorPanel, {
    props: { entry: entry(), accountId: 1, accounts },
  })
  await flushPromises()

  const input = wrapper.get('[data-test="label-input"]')
  await input.trigger('focus')
  await input.setValue('Pets')
  await wrapper.get('[data-test="label-create"]').trigger('click')
  await flushPromises()
  expect(createLabel).toHaveBeenCalledWith('Pets', undefined)

  await wrapper.get('form').trigger('submit')
  expect(wrapper.emitted('submit')?.at(-1)?.[0]).toMatchObject({ label_id: 9 })
})
