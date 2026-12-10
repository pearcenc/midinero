import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { cancelCodexLogin, getCodexStatus, startCodexLogin } from '@/api/settings'
import type { CodexStatus } from '@/api/types'
import CodexSignInPanel from '@/components/CodexSignInPanel.vue'

vi.mock('@/api/settings', () => ({
  cancelCodexLogin: vi.fn(),
  getCodexStatus: vi.fn(),
  startCodexLogin: vi.fn(),
}))

const signedOut: CodexStatus = {
  state: 'signed_out',
  mode: 'none',
  reason: null,
  code_expires_at: null,
}

describe('CodexSignInPanel', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(getCodexStatus).mockResolvedValue(signedOut)
  })

  it('shows a one-time code only in the initiating panel and lets Admin cancel', async () => {
    vi.mocked(startCodexLogin).mockResolvedValue({
      verification_url: 'https://auth.example.test/codex/device',
      user_code: 'FAKE-C0DE1',
      expires_at: '2100-01-01T00:00:00Z',
    })
    vi.mocked(getCodexStatus)
      .mockResolvedValueOnce(signedOut)
      .mockResolvedValueOnce({
        ...signedOut,
        state: 'pending',
        code_expires_at: '2100-01-01T00:00:00Z',
      })
    vi.mocked(cancelCodexLogin).mockResolvedValue(signedOut)
    const wrapper = mount(CodexSignInPanel)
    await flushPromises()
    await wrapper.get('[data-test="codex-sign-in"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-test="codex-code"]').text()).toBe('FAKE-C0DE1')
    expect(wrapper.get('[data-test="codex-link"]').attributes('href')).toBe(
      'https://auth.example.test/codex/device',
    )
    await wrapper.get('[data-test="codex-cancel"]').trigger('click')
    await flushPromises()
    expect(cancelCodexLogin).toHaveBeenCalledOnce()
    expect(wrapper.find('[data-test="codex-code"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('shows pending elsewhere without redisplaying a lost code', async () => {
    vi.mocked(getCodexStatus).mockResolvedValue({
      ...signedOut,
      state: 'pending',
      code_expires_at: '2100-01-01T00:00:00Z',
    })
    const wrapper = mount(CodexSignInPanel)
    await flushPromises()
    expect(wrapper.get('[data-test="codex-pending-elsewhere"]').text()).toContain(
      'Cancel it',
    )
    expect(wrapper.find('[data-test="codex-code"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('shows signed-in, signed-out, and failed actions', async () => {
    const wrapper = mount(CodexSignInPanel)
    await flushPromises()
    expect(wrapper.find('[data-test="codex-sign-in"]').exists()).toBe(true)
    vi.mocked(getCodexStatus).mockResolvedValue({
      ...signedOut,
      state: 'signed_in',
      mode: 'chatgpt',
    })
    wrapper.unmount()

    const signedIn = mount(CodexSignInPanel)
    await flushPromises()
    expect(signedIn.find('[data-test="codex-sign-out"]').exists()).toBe(true)
    signedIn.unmount()

    vi.mocked(getCodexStatus).mockResolvedValue({
      ...signedOut,
      state: 'failed',
      reason: 'The sign-in code expired',
    })
    const failed = mount(CodexSignInPanel)
    await flushPromises()
    expect(failed.get('[data-test="codex-reason"]').text()).toContain('expired')
    expect(failed.get('[data-test="codex-sign-in"]').text()).toContain('again')
    failed.unmount()
  })
})
