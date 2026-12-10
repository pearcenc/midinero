import type { Page } from '@playwright/test'

/**
 * Native-dialog helpers for delete confirmations.
 *
 * The app confirms destructive deletes with the browser's native
 * `window.confirm`. Playwright auto-dismisses unhandled dialogs (which would
 * cancel the delete), so tests that expect a delete to succeed must register a
 * handler that calls `dialog.accept()`.
 *
 * Each call replaces any previously installed dialog handler on the page (we
 * own these listeners) so a test can switch between accepting and dismissing
 * without conflicting handlers racing on the same dialog.
 */

/** Accept every native dialog that appears on the page. */
export function acceptConfirms(page: Page): void {
  page.removeAllListeners('dialog')
  page.on('dialog', (dialog) => {
    void dialog.accept()
  })
}

/** Dismiss (cancel) every native dialog that appears on the page. */
export function dismissConfirms(page: Page): void {
  page.removeAllListeners('dialog')
  page.on('dialog', (dialog) => {
    void dialog.dismiss()
  })
}
