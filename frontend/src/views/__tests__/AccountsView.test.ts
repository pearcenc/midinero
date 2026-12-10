import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'

import AccountsView from '@/views/AccountsView.vue'
import { listAccounts, updateAccount } from '@/api/accounts'

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
  deleteAccount: vi.fn(),
}))

function mountView() {
  return mount(AccountsView, {
    global: {
      plugins: [createPinia()],
      stubs: { RouterLink: RouterLinkStub },
    },
  })
}

describe('AccountsView', () => {
  it('uses native constraint validation on the account-name control', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    const wrapper = mountView()
    await flushPromises()

    // The create-account form relies on HTML constraint validation: the name
    // control is required and the form must NOT set novalidate.
    const nameEl = wrapper.find('[data-test="account-name"]')
      .element as HTMLInputElement
    expect(nameEl.hasAttribute('required')).toBe(true)

    const form = wrapper.find('[data-test="create-account-form"]')
      .element as HTMLFormElement
    expect(form.hasAttribute('novalidate')).toBe(false)
  })

  it('renders the account list and per-row data-test hooks', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      {
        id: 1,
        name: 'Checking',
        kind: 'checking',
        opening_balance: '500.00',
        current_balance: '10.00',
      },
      {
        id: 2,
        name: 'Card',
        kind: 'credit',
        opening_balance: '0',
        current_balance: '-5.00',
      },
    ] as never)
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.findAll('.account-row').length).toBe(2)
    expect(wrapper.find('[data-test="account-kind"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="create-account"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-test="opening-balance"]').length).toBe(2)
    // Every account kind uses the same signed currency formatting.
    expect(wrapper.findAll('.account-row')[0].find('.acct-balance').text()).toBe(
      '$10.00',
    )
    expect(wrapper.findAll('.account-row')[1].find('.acct-balance').text()).toBe(
      '-$5.00',
    )
  })

  it('commits an opening-balance edit and reloads the list', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      {
        id: 1,
        name: 'Checking',
        kind: 'checking',
        opening_balance: '500.00',
        current_balance: '510.00',
      },
    ] as never)
    vi.mocked(updateAccount).mockResolvedValue({} as never)
    const wrapper = mountView()
    await flushPromises()
    // Zero the mount-time call so we assert only the edit-induced reload.
    vi.mocked(listAccounts).mockClear()

    const input = wrapper.find('[data-test="opening-balance"]')
    await input.setValue('750.00')
    await input.trigger('change')
    await flushPromises()

    expect(updateAccount).toHaveBeenCalledWith(1, { opening_balance: '750.00' })
    expect(listAccounts).toHaveBeenCalled()
  })

  it('persists a statement-cycle day change for a credit card (AC.2)', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      {
        id: 3,
        name: 'Card',
        kind: 'credit',
        opening_balance: '0',
        current_balance: '-100.00',
        statement_close_day: 26,
        payment_due_day: 24,
        statement_balance: '-100.00',
        statement_balance_asof: '2026-08-17',
      },
    ] as never)
    vi.mocked(updateAccount).mockResolvedValue({} as never)
    const wrapper = mountView()
    await flushPromises()
    vi.mocked(listAccounts).mockClear()

    const close = wrapper.find('[data-test="close-3"]')
    expect(close.exists()).toBe(true)
    await close.setValue('12')
    await close.trigger('change')
    await flushPromises()

    expect(updateAccount).toHaveBeenCalledWith(3, { statement_close_day: 12 })
    expect(listAccounts).toHaveBeenCalled()
  })

  it('shows no cycle selects for a bank account', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      {
        id: 1,
        name: 'Checking',
        kind: 'checking',
        opening_balance: '500.00',
        current_balance: '510.00',
      },
    ] as never)
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.find('[data-test^="close-"]').exists()).toBe(false)
    expect(wrapper.find('[data-test^="due-"]').exists()).toBe(false)
  })

  it('offers HELOC as an account kind', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    const wrapper = mountView()
    await flushPromises()

    const options = wrapper
      .find('[data-test="account-kind"]')
      .findAll('option')
      .map((o) => o.attributes('value'))
    expect(options).toEqual(['checking', 'savings', 'credit', 'heloc'])
  })

  it('labels a HELOC and shows its balance owed negatively, like a card', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      {
        id: 7,
        name: 'Home Equity Line',
        kind: 'heloc',
        opening_balance: '-41750.00',
        current_balance: '-42500.00',
      },
    ] as never)
    const wrapper = mountView()
    await flushPromises()

    const row = wrapper.findAll('.account-row')[0]
    expect(row.find('.acct-kind').text()).toBe('HELOC')
    expect(row.find('.acct-balance').text()).toBe('-$42,500.00')
    // Statement-cycle selects belong to a credit card, not a HELOC.
    expect(wrapper.find('[data-test^="close-"]').exists()).toBe(false)
    expect(wrapper.find('[data-test^="due-"]').exists()).toBe(false)
  })
})
