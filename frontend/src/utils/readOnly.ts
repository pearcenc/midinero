/**
 * The one sentence a disabled control shows a read-only viewer (feature #0183).
 *
 * Protected financial-write controls are **hidden** by default — a disabled
 * control still advertises a capability the viewer will never have, and a screen
 * of greyed buttons reads as malfunction. Where hiding one would leave a
 * confusing gap in an action row or collapse a table cell, it is disabled
 * instead and carries this title, so the absence is explained rather than
 * mysterious.
 */
export const READ_ONLY_TITLE =
  'Read-only view: financial records and scheduled bills or deposits cannot be changed.'
