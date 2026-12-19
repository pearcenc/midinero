import { createPinia, setActivePinia } from 'pinia'
import { effectScope, nextTick, ref } from 'vue'
import { flushPromises } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import { useDataSyncStore, useServerRefresh } from '@/stores/dataSync'

const epoch = 'a'.repeat(32)
const replacement = 'b'.repeat(32)

describe('live revisions', () => {
  it('catches up at startup and across reconnects and process replacement', () => {
    setActivePinia(createPinia())
    const sync = useDataSyncStore()
    sync.receive(`${epoch}/0/0`)
    sync.receive(`${epoch}/0/0`)
    expect([sync.database, sync.runtime, sync.any]).toEqual([1, 1, 1])
    sync.receive(`${epoch}/0/3`)
    sync.receive(`${epoch}/5/3`)
    expect([sync.database, sync.runtime, sync.any]).toEqual([2, 2, 3])
    sync.receive(`${replacement}/0/0`)
    sync.receive('malformed')
    expect([sync.database, sync.runtime, sync.any]).toEqual([3, 3, 4])
  })

  it('stages revisions during a draft, coalesces a burst during a read, and stops on dispose', async () => {
    setActivePinia(createPinia())
    const sync = useDataSyncStore()
    const scope = effectScope()
    const editing = ref(true)
    let finish!: () => void
    const reload = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve
        }),
    )
    scope.run(() => useServerRefresh(reload, 'database', () => editing.value))
    sync.receive(`${epoch}/0/0`)
    sync.receive(`${epoch}/1/0`)
    await nextTick()
    expect(reload).not.toHaveBeenCalled()
    editing.value = false
    await nextTick()
    expect(reload).toHaveBeenCalledTimes(1)
    sync.receive(`${epoch}/2/0`)
    sync.receive(`${epoch}/3/0`)
    await nextTick()
    expect(reload).toHaveBeenCalledTimes(1)
    finish()
    await flushPromises()
    expect(reload).toHaveBeenCalledTimes(2)
    scope.stop()
    sync.receive(`${epoch}/4/0`)
    finish()
    await flushPromises()
    expect(reload).toHaveBeenCalledTimes(2)
  })

  it('retries a failed revision on same-cursor reconnect without retrying in a loop', async () => {
    setActivePinia(createPinia())
    const sync = useDataSyncStore()
    const scope = effectScope()
    let reject!: (reason: Error) => void
    const reload = vi
      .fn<() => Promise<unknown>>()
      .mockImplementationOnce(
        () =>
          new Promise((_resolve, fail) => {
            reject = fail
          }),
      )
      .mockResolvedValueOnce(undefined)
    scope.run(() => useServerRefresh(reload))
    sync.receive(`${epoch}/0/0`)
    await nextTick()
    reject(new Error('connection lost during the read'))
    await flushPromises()
    expect(reload).toHaveBeenCalledTimes(1)

    sync.connection++
    sync.receive(`${epoch}/0/0`)
    await flushPromises()
    expect(reload).toHaveBeenCalledTimes(2)
    sync.connection++
    await flushPromises()
    expect(reload).toHaveBeenCalledTimes(2)
    scope.stop()
  })
})
