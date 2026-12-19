import { onScopeDispose, ref, watch } from 'vue'
import { defineStore, type Pinia } from 'pinia'

type Scope = 'database' | 'runtime' | 'any' | 'connection'

export const useDataSyncStore = defineStore('dataSync', () => {
  const database = ref(0)
  const runtime = ref(0)
  const any = ref(0)
  const connection = ref(0)
  let last: string[] = []

  function receive(revision: string): void {
    const next = revision.split('/')
    if (next.length !== 3 || !/^[a-f0-9]{32}\/\d+\/\d+$/.test(revision)) return
    const restarted = next[0] !== last[0]
    const dataChanged = restarted || next[1] !== last[1]
    const runtimeChanged = restarted || next[2] !== last[2]
    last = next
    if (dataChanged) database.value++
    if (runtimeChanged) runtime.value++
    if (dataChanged || runtimeChanged) any.value++
  }

  return { database, runtime, any, connection, receive }
})

/** Establish the cursor before initial reads, with a short fallback for an unavailable feed. */
export function openLiveUpdates(pinia: Pinia): {
  ready: Promise<void>
  close: () => void
} {
  const sync = useDataSyncStore(pinia)
  const stream = new EventSource('/api/live-updates')
  const ready = new Promise<void>((resolve) => {
    const timeout = setTimeout(resolve, 250)
    stream.onopen = () => sync.connection++
    stream.onmessage = (event: MessageEvent<string>) => {
      sync.receive(event.data)
      clearTimeout(timeout)
      resolve()
    }
    stream.onerror = () => {
      clearTimeout(timeout)
      resolve()
    }
  })
  return { ready, close: () => stream.close() }
}

/** Refetch mounted consumers, staging the newest revision while a read or edit is busy. */
export function useServerRefresh(
  refresh: () => void | Promise<unknown>,
  scope: Scope = 'database',
  blocked: () => boolean = () => false,
  initialRevision?: number,
): void {
  const sync = useDataSyncStore()
  let applied = initialRevision ?? sync[scope]
  let attempted: { revision: number; connection: number } | undefined
  let active = true
  let pending = false

  async function drain(): Promise<void> {
    const revision = sync[scope]
    const connection = sync.connection
    if (!active || pending || blocked() || applied === revision) return
    if (attempted?.revision === revision && attempted.connection === connection) return

    attempted = { revision, connection }
    pending = true
    try {
      if ((await refresh()) !== false) applied = revision
    } catch {
      // The next revision or connection retries a failed read.
    } finally {
      pending = false
      void drain()
    }
  }

  watch([() => sync[scope], () => sync.connection, blocked], () => void drain(), {
    immediate: true,
  })
  onScopeDispose(() => {
    active = false
  })
}
