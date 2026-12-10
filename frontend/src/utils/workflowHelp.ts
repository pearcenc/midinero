export type HelpTopic = 'bills' | 'forecast' | 'skip'
export const WORKFLOW_HELP = {
  bills: {
    title: 'Plan cash with scheduled bills',
    tooltip:
      'Schedules plan cash through bank accounts. Label actual spending; you do not need to match every purchase.',
  },
  forecast: {
    title: 'Read the cash forecast',
    tooltip:
      'Schedules estimate future bank cash, not one-to-one purchase matches. Card payoff projections depend on imported balances.',
  },
  skip: {
    title: 'When to skip an occurrence',
    tooltip:
      'Advance the selected occurrence(s) and remove their scheduled forecast impact. Actual spending stays in the ledger; skipping does not mean an expense never happened.',
  },
} satisfies Record<HelpTopic, { title: string; tooltip: string }>

export const SKIP_TOOLTIP = WORKFLOW_HELP.skip.tooltip
