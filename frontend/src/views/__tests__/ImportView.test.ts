import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ImportView from '@/views/ImportView.vue'
import { createAccount, listAccounts, listIdentifiers } from '@/api/accounts'
import { commitImport, parseImport } from '@/api/import'

const push = vi.fn()
const { query } = vi.hoisted(() => ({ query: {} as Record<string, string> }))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push }),
  useRoute: () => ({ query }),
}))

vi.mock('@/api/accounts', () => ({
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
  deleteAccount: vi.fn(),
  listIdentifiers: vi.fn(),
}))

vi.mock('@/api/import', () => ({
  parseImport: vi.fn(),
  commitImport: vi.fn(),
}))

const PREVIEW = {
  kind: 'credit',
  source_kind: 'credit',
  account_kind: 'credit',
  identifiers: { account_number: '9000000501' },
  institution_id: '10898',
  transaction_count: 1,
  total_amount: '-10.00',
  bound_account_id: null,
  transactions: [],
}

function mountView() {
  return mount(ImportView, { global: { plugins: [createPinia()] } })
}

beforeEach(() => {
  vi.clearAllMocks()
  push.mockClear()
  for (const key of Object.keys(query)) delete query[key]
})

/** Point the file input at a fake file and run the parse flow. */
async function selectAndParse(wrapper: ReturnType<typeof mountView>) {
  const input = wrapper.find('[data-test="file-input"]')
  const fakeFile = new File(['x'], 'card.qfx', { type: 'application/qfx' })
  Object.defineProperty(input.element, 'files', { value: [fakeFile] })
  await input.trigger('change')
  await wrapper.find('[data-test="parse-button"]').trigger('click')
  await flushPromises()
}

describe('ImportView', () => {
  it('rejects committing a different source into an already-bound account', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      { id: 9, name: 'Apple Card', kind: 'credit' },
    ] as never)
    vi.mocked(listIdentifiers).mockResolvedValue([
      // Account is bound to a DIFFERENT source (Apple) than this Chase file.
      { id: 1, account_id: 9, kind: 'credit', account_number: 'b63a7118-9600' },
    ] as never)
    vi.mocked(parseImport).mockResolvedValue(PREVIEW as never)
    vi.mocked(commitImport).mockResolvedValue({ inserted_count: 0 } as never)

    const wrapper = mountView()
    await flushPromises()
    await selectAndParse(wrapper)

    // Pick the existing (mismatched) account rather than creating a new one.
    await wrapper.find('[data-test="target-account"]').setValue('9')
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()

    expect(commitImport).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="import-error"]').text()).toContain(
      'different card or bank',
    )
  })

  it('still routes to the matching account for the same source', async () => {
    vi.mocked(listAccounts).mockResolvedValue([
      { id: 9, name: 'Chase', kind: 'credit' },
    ] as never)
    vi.mocked(listIdentifiers).mockResolvedValue([
      { id: 2, account_id: 9, kind: 'credit', account_number: '9000000501' },
    ] as never)
    vi.mocked(parseImport).mockResolvedValue(PREVIEW as never)
    vi.mocked(commitImport).mockResolvedValue({ inserted_count: 1 } as never)

    const wrapper = mountView()
    await flushPromises()
    await selectAndParse(wrapper)

    await wrapper.find('[data-test="target-account"]').setValue('9')
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()

    expect(commitImport).toHaveBeenCalledTimes(1)
  })

  it('creates a new credit account when "create new" is toggled', async () => {
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(parseImport).mockResolvedValue(PREVIEW as never)
    vi.mocked(createAccount).mockResolvedValue({ id: 3 } as never)
    vi.mocked(commitImport).mockResolvedValue({ inserted_count: 1 } as never)

    const wrapper = mountView()
    await flushPromises()
    await selectAndParse(wrapper)

    await wrapper.find('[data-test="create-new-toggle"]').setValue(true)
    // The created account's type is auto-derived from the file and shown as a
    // read-only confirmation — a credit-card statement creates a Credit card
    // account with no way to pick wrongly.
    const readout = wrapper.find('[data-test="new-account-kind-readout"]')
    expect(readout.exists()).toBe(true)
    expect(readout.text()).toContain('Credit card')
    await wrapper.find('[data-test="new-account-name"]').setValue('New Card')
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()

    expect(createAccount).toHaveBeenCalledWith({
      name: 'New Card',
      kind: 'credit',
    })
    expect(commitImport).toHaveBeenCalledTimes(1)
  })

  it('derives a bank statement as a checking account with a read-only readout', async () => {
    const bankPreview = {
      ...PREVIEW,
      kind: 'bank',
      source_kind: 'bank',
      account_kind: 'checking',
      identifiers: { account_number: '000123456789' },
    }
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(parseImport).mockResolvedValue(bankPreview as never)
    vi.mocked(createAccount).mockResolvedValue({ id: 4 } as never)
    vi.mocked(commitImport).mockResolvedValue({ inserted_count: 1 } as never)

    const wrapper = mountView()
    await flushPromises()
    await selectAndParse(wrapper)

    await wrapper.find('[data-test="create-new-toggle"]').setValue(true)
    expect(wrapper.find('[data-test="new-account-kind-readout"]').text()).toContain(
      'Checking',
    )
    await wrapper.find('[data-test="new-account-name"]').setValue('Checking Acct')
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()

    expect(createAccount).toHaveBeenCalledWith({
      name: 'Checking Acct',
      kind: 'checking',
    })
    expect(commitImport).toHaveBeenCalledTimes(1)
  })

  it('derives a credit-line statement as a HELOC account', async () => {
    // A HELOC ships in the *bank* container marked ACCTTYPE=CREDITLINE, so the
    // identifier kind is 'bank' while the account it belongs in is a HELOC.
    const helocPreview = {
      ...PREVIEW,
      kind: 'bank',
      source_kind: 'heloc',
      account_kind: 'heloc',
      identifiers: { account_number: '000000000000' },
    }
    vi.mocked(listAccounts).mockResolvedValue([] as never)
    vi.mocked(parseImport).mockResolvedValue(helocPreview as never)
    vi.mocked(createAccount).mockResolvedValue({ id: 7 } as never)
    vi.mocked(commitImport).mockResolvedValue({ inserted_count: 3 } as never)

    const wrapper = mountView()
    await flushPromises()
    await selectAndParse(wrapper)

    await wrapper.find('[data-test="create-new-toggle"]').setValue(true)
    expect(wrapper.find('[data-test="new-account-kind-readout"]').text()).toContain(
      'HELOC',
    )
    await wrapper.find('[data-test="new-account-name"]').setValue('Home Equity Line')
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()

    expect(createAccount).toHaveBeenCalledWith({
      name: 'Home Equity Line',
      kind: 'heloc',
    })
    expect(commitImport).toHaveBeenCalledTimes(1)
  })

  it('refuses to import a credit-line statement into a checking account', async () => {
    const helocPreview = {
      ...PREVIEW,
      kind: 'bank',
      source_kind: 'heloc',
      account_kind: 'heloc',
      identifiers: { account_number: '000000000000' },
    }
    vi.mocked(listAccounts).mockResolvedValue([
      { id: 1, name: 'Checking', kind: 'checking' },
    ] as never)
    vi.mocked(listIdentifiers).mockResolvedValue([] as never)
    vi.mocked(parseImport).mockResolvedValue(helocPreview as never)

    const wrapper = mountView()
    await flushPromises()
    await selectAndParse(wrapper)

    await wrapper.find('[data-test="target-account"]').setValue('1')
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()

    expect(commitImport).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="import-error"]').text()).toContain('HELOC')
  })

  it('refuses to import a bank statement into a HELOC account', async () => {
    const bankPreview = {
      ...PREVIEW,
      kind: 'bank',
      source_kind: 'bank',
      account_kind: 'checking',
      identifiers: { account_number: '000123456789' },
    }
    vi.mocked(listAccounts).mockResolvedValue([
      { id: 7, name: 'Home Equity Line', kind: 'heloc' },
    ] as never)
    vi.mocked(listIdentifiers).mockResolvedValue([] as never)
    vi.mocked(parseImport).mockResolvedValue(bankPreview as never)

    const wrapper = mountView()
    await flushPromises()
    await selectAndParse(wrapper)

    await wrapper.find('[data-test="target-account"]').setValue('7')
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()

    expect(commitImport).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="import-error"]').text()).toContain(
      'Checking or Savings',
    )
  })

  it('auto-routes a bound source to its account with a non-editable readout', async () => {
    // The source is already bound to account 9 (Chase).
    const boundPreview = { ...PREVIEW, bound_account_id: 9 }
    vi.mocked(listAccounts).mockResolvedValue([
      { id: 9, name: 'Chase', kind: 'credit' },
    ] as never)
    vi.mocked(listIdentifiers).mockResolvedValue([
      // Account 9 is bound to this exact source, so the bundling guard passes.
      { id: 2, account_id: 9, kind: 'credit', account_number: '9000000501' },
    ] as never)
    vi.mocked(parseImport).mockResolvedValue(boundPreview as never)
    vi.mocked(commitImport).mockResolvedValue({ inserted_count: 1 } as never)

    const wrapper = mountView()
    await flushPromises()
    await selectAndParse(wrapper)

    // Bound case: no pick/create UI at all, just the readout with the name.
    expect(wrapper.find('[data-test="target-account"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="create-new-toggle"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="bound-account"]').text()).toContain('Chase')

    // Commit posts straight to the bound id, with no user selection needed.
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()

    expect(commitImport).toHaveBeenCalledTimes(1)
    expect(commitImport).toHaveBeenLastCalledWith(expect.any(File), 9)
  })

  it('loads a statement handed over from the chat and warns about a repeat', async () => {
    Object.assign(query, { session: '5', upload: '41', name: 'statement.qfx' })
    vi.mocked(listAccounts).mockResolvedValue([
      {
        id: 3,
        name: 'Card',
        kind: 'credit',
        opening_balance: '0',
        current_balance: '0',
      },
    ] as never)
    vi.mocked(parseImport).mockResolvedValue({
      ...PREVIEW,
      bound_account_id: 3,
      repeat_warning: 'This file was already imported into Card on 2026-10-01.',
    } as never)
    vi.mocked(commitImport).mockResolvedValue({
      account_id: 3,
      inserted_count: 0,
      skipped_count: 1,
    } as never)
    const wrapper = mountView()
    await flushPromises()
    expect(parseImport).toHaveBeenCalledWith({ chatSessionId: 5, uploadId: 41 })
    expect(wrapper.find('[data-test="chat-upload-source"]').text()).toContain(
      'statement.qfx',
    )
    expect(wrapper.find('[data-test="repeat-warning"]').text()).toContain(
      'already imported',
    )
    await wrapper.find('[data-test="commit-button"]').trigger('click')
    await flushPromises()
    expect(commitImport).toHaveBeenCalledWith({ chatSessionId: 5, uploadId: 41 }, 3)
  })
})
