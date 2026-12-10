/**
 * Shared scroll primitives for ledger-like lists that page toward older rows.
 * The list opens at its newest tail, then loads older pages near the top edge.
 */
export const PROGRESSIVE_LOAD_THRESHOLD = 36 * 6 * 2

export function isNearTop(element: HTMLElement, threshold: number): boolean {
  return element.scrollTop < threshold
}

/** Keep the same rows in view after older rows are prepended. */
export function preserveScrollAfterPrepend(
  element: HTMLElement,
  previousScrollTop: number,
  previousScrollHeight: number,
): void {
  element.scrollTop = previousScrollTop + (element.scrollHeight - previousScrollHeight)
}
