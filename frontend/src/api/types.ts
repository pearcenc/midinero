/**
 * Shared types mirroring the backend schemas. Amounts arrive as JSON-safe
 * decimal strings and are parsed to numbers only for display (see money.ts).
 */

/**
 * `heloc` is a home-equity line of credit (feature #0175): a revolving debt
 * facility that carries the *same* signed-balance convention as `credit` —
 * debt is negative, a draw is negative, a payment is positive.
 */
export type AccountKind = 'checking' | 'savings' | 'credit' | 'heloc'
export type IdentifierKind = 'bank' | 'credit'
/** How a ledger row's sign was determined (issue #0037). */
export type EntryKind = 'manual' | 'withdrawal' | 'deposit' | 'transfer'

export interface Account {
  id: number
  name: string
  kind: AccountKind
  institution_name: string | null
  opening_balance: string
  current_balance: string | null
  /** Credit-card statement-close / payment-due day-of-month (1–28, nullable). */
  statement_close_day: number | null
  payment_due_day: number | null
  /** Bank-reported statement balance (QFX LEDGERBAL) and its as-of date. */
  statement_balance: string | null
  statement_balance_asof: string | null
  /**
   * HELOC facility terms (feature #0175): the total line and the current annual
   * percentage rate. Null on every other account kind, and on a HELOC whose
   * terms have not been recorded — midinero never guesses them.
   */
  credit_limit: string | null
  interest_rate: string | null
}

/**
 * One dated set of lender-reported HELOC figures. Every value here is a *fact
 * as of `as_of`*, never a midinero calculation, and every field is
 * independently optional — a null means the lender did not report it, while
 * `"0.00"` is a genuine zero.
 */
export interface HelocSnapshot {
  id: number
  account_id: number
  as_of: string
  amount_due: string | null
  next_due_date: string | null
  payoff_amount: string | null
  payoff_through_date: string | null
  interest_ytd: string | null
  interest_prior_year: string | null
  late_fees: string | null
  source: 'lender_reported'
}

/**
 * Values midinero *calculates* from the signed ledger balance and the facility
 * terms. `balance` is the shared signed balance (negative when the facility
 * owes money); `amount_owed` is its positive magnitude and must only ever be
 * shown under the label "Amount owed". `available_credit` and
 * `utilization_percent` are null when no credit limit is recorded.
 */
export interface HelocDerived {
  balance: string
  amount_owed: string
  account_credit: string
  available_credit: string | null
  utilization_percent: string | null
}

/** The composed HELOC account view: ledger facts, derivations, lender facts. */
export interface HelocDetail {
  account: Account
  derived: HelocDerived
  snapshot: HelocSnapshot | null
  snapshot_stale: boolean
  stale_after_days: number
}

/** The lender figures a user records for a HELOC, with the terms they update. */
export interface HelocSnapshotSubmit {
  as_of: string
  credit_limit?: string | null
  interest_rate?: string | null
  amount_due?: string | null
  next_due_date?: string | null
  payoff_amount?: string | null
  payoff_through_date?: string | null
  interest_ytd?: string | null
  interest_prior_year?: string | null
  late_fees?: string | null
}

export interface Identifier {
  id: number
  account_id: number
  kind: IdentifierKind
  routing_number: string | null
  account_number: string
  institution_id: string | null
}

export interface LedgerEntry {
  label_id?: number | null
  id: number
  date: string
  amount: string
  /** Signed amount's kind; drives the editor tab and edit sign (issue #0037). */
  kind?: EntryKind
  payee: string
  memo: string | null
  check_num: string | null
  source: string
  status:
    | 'manual'
    | 'imported'
    | 'imported_edited'
    | 'money_imported'
    | 'money_imported_edited'
  /** Three-state match model (issue #0021): matched / can_match / no_match. */
  match_state: 'matched' | 'can_match' | 'no_match'
  running_balance: string
  label?: Label | null
  original_amount?: string | null
  original_date?: string | null
  original_payee?: string | null
  original_memo?: string | null
  original_check_num?: string | null
  original_fitid?: string | null
  reconciliation?: Reconciliation | null
  manual_match?: ManualMatch | null
  /** The double entry this leg belongs to, when kind is 'transfer'. */
  transfer?: Transfer | null
}

/** The two-leg double entry a 'transfer' ledger row belongs to (issue #0037). */
export interface Transfer {
  id: number
  from_entry_id: number
  to_entry_id: number
  from_account_id: number
  to_account_id: number
}

/**
 * An imported entry's match to an unreconciled manual ledger entry (issue
 * #0035). `proposed` renders an Accept/Unmatch affordance (the manual entry
 * still exists, described by the manual_* fields); `accepted` marks the entry
 * matched — the manual copy has been deleted (manual_* fields null).
 */
export interface ManualMatch {
  link_id: number
  status: 'proposed' | 'accepted'
  source: 'auto' | 'manual'
  manual_entry_id: number | null
  manual_payee: string | null
  manual_date: string | null
  manual_amount: string | null
}

/**
 * The active reconciliation link for a ledger entry (Phase 6). `proposed`
 * links render an expanded super row comparing bank vs bill with Accept/Change;
 * `accepted` links render collapsed with a "matched" indicator. The bank's
 * values always win on match (the entry keeps its own payee/date/amount).
 */
export interface Reconciliation {
  link_id: number
  status: 'proposed' | 'accepted'
  source: 'auto' | 'manual'
  occurrence_id: number
  due_date: string
  scheduled_amount: string
  item_id: number
  series_payee: string
  kind: 'bill' | 'deposit'
}

export interface LedgerPage {
  account_id: number
  balance_before: string
  entries: LedgerEntry[]
  /** Cursor of the oldest loaded row; pass as `before` to fetch older rows. */
  prev_cursor: string | null
  /** Cursor of the newest loaded row; pass as `after` to fetch newer rows. */
  next_cursor: string | null
}

/**
 * One matching ledger row in search results. Deliberately has no
 * `running_balance` (matches aren't contiguous in the ledger) and carries the
 * owning account so a cross-account search can annotate it (feature #0069).
 */
export interface LedgerSearchEntry {
  label_id?: number | null
  id: number
  account_id: number
  account_name: string | null
  date: string
  amount: string
  kind?: EntryKind
  payee: string
  memo: string | null
  check_num: string | null
  source: string
  status: LedgerEntry['status']
  match_state: LedgerEntry['match_state']
  label?: Label | null
  original_amount?: string | null
  original_date?: string | null
  original_payee?: string | null
  original_memo?: string | null
  original_check_num?: string | null
  original_fitid?: string | null
}

/** One page of ledger search matches, ascending; totals span the whole set. */
export interface LedgerSearchPage {
  entries: LedgerSearchEntry[]
  /** Match count over the entire filtered result set (not just this page). */
  total_matches: number
  /** Sum of the matched signed amounts over the entire result set. */
  total_sum: string
  /** Cursor for the next older page; `null` when no older matches exist. */
  prev_cursor: string | null
  next_cursor: string | null
}

/** Server-side search filters; all optional, applied conjunctively. */
export interface LedgerSearchQuery {
  label_scope?: number | 'unlabelled'
  budget_direction?: 'outflow' | 'inflow'
  q?: string
  /** Narrow to a single account; omit to search all accounts. */
  account_id?: number
  date_from?: string
  date_to?: string
  amount_min?: string
  amount_max?: string
  kind?: EntryKind
  /** A label name, or `__no_label__` for unlabelled entries. */
  label?: string
  before?: string
  limit?: number
}

/** The selection fields shared by the bulk Set label and selection endpoints. */
export interface LedgerSearchSelection extends Omit<
  LedgerSearchQuery,
  'before' | 'limit'
> {
  entry_ids?: number[]
  select_all?: boolean
  excluded_entry_ids?: number[]
}

/** Sets one label (an id) or none (null) on every selected entry. */
export interface LedgerSearchBulkLabelRequest extends LedgerSearchSelection {
  label_id: number | null
}

/** `uniform: false` means mixed; `uniform: true, label_id: null` means all unlabelled. */
export interface LedgerSearchLabelSelection {
  uniform: boolean
  label_id: number | null
}

export interface ImportTxn {
  trntype: string
  date: string
  amount: string
  fitid: string | null
  name: string
  memo: string | null
  check_num: string | null
}

export interface ImportPreview {
  kind: IdentifierKind
  /**
   * The source family the statement describes. A HELOC ships in the *bank*
   * container marked `ACCTTYPE=CREDITLINE`, so it shares `kind: 'bank'` with
   * checking/savings but must never share an account with them (story #0177).
   */
  source_kind: 'bank' | 'credit' | 'heloc'
  /** The account kind a first import creates — the file decides, not the user. */
  account_kind: AccountKind
  identifiers: Identifier
  institution_id: string | null
  transactions: ImportTxn[]
  transaction_count: number
  total_amount: string
  bound_account_id: number | null
  /** Set when this file, or its account and dates, was imported before (#0417). */
  repeat_warning?: string | null
}

export interface ImportSummary {
  account_id: number
  account_name: string | null
  inserted_count: number
  skipped_count: number
}

// ---- payees / labels / recurring -------------------------------------------

export interface Payee {
  id: number
  name: string
}

/** A label: at most one per ledger entry or recurring series (#0304). */
export interface Label {
  id: number
  name: string
  /** CSS hex color used to render this label as an outline pill. */
  color: string
  /** Persisted inclusion preference for the Budget page. */
  spending_visible: boolean
}

/** A label as returned by the labels list endpoint — carries its usage. */
export interface LabelWithUsage extends Label {
  /** Distinct ledger entries + recurring series carrying the label. */
  usage: number
}

export type RecurringKind = 'bill' | 'deposit'
export type OccurrenceStatus = 'pending' | 'entered' | 'skipped' | 'dismissed'

export interface FrequencyOption {
  key: string
  label: string
  months: number
  days: number
}

export interface RecurringGridRow {
  budget_only: boolean
  label_id?: number | null
  id: number
  kind: RecurringKind
  payee: string
  payee_id: number | null
  to_account_id?: number | null
  account_id: number
  account_name: string | null
  amount: string
  frequency: string
  frequency_label: string
  next_date: string
  anchor_day?: number | null
  remaining_count: number | null
  memo: string | null
  active: boolean
  label: Label | null
  due_date: string | null
  occurrence_status: OccurrenceStatus | null
  /** The current occurrence's effective amount (its override, else `amount`). */
  scheduled_amount: string | null
  /** The current occurrence has its own amount, different from the series'. */
  amount_overridden: boolean
  overdue_days: number
  last_posted: string | null
  liveness: string
}

/** One upcoming occurrence of a series; `amount` is its effective amount. */
export interface RecurringOccurrence {
  due_date: string
  amount: string
  overridden: boolean
  pending: boolean
}

export interface RecurringOccurrences {
  item_id: number
  series_amount: string
  occurrences: RecurringOccurrence[]
}

/** Set one occurrence's amount; `null` clears the override. */
export interface OccurrenceAmountEdit {
  due_date: string
  amount: string | null
}

export interface OverrideImpact {
  discarded_count: number
  discarded_dates: string[]
}

// ---- import from Microsoft Money (Phase 4) ----------------------------------

export interface MoneyImportAccount {
  name: string
  bill_count: number
  deposit_count: number
  /** Real register rows (posted history) that Money account carries. */
  posting_count: number
  /** App account the Money account resolves to; null means the commit creates it. */
  reused_account_id: number | null
}

export interface MoneyImportSeries {
  kind: RecurringKind
  payee: string
  amount: string
  frequency: string
  frequency_label: string
  next_due: string
  last_posted: string | null
  long_unpaid: boolean
  money_account: string
}

export interface MoneyImportPreview {
  label_sources: string[]
  label_defaults: Record<string, string | null>
  label_conflicts: string[]
  parse_id: string
  accounts: MoneyImportAccount[]
  series: MoneyImportSeries[]
  bill_count: number
  deposit_count: number
  /** Total real posted history (ledger rows) a commit will import. */
  register_count: number
}

export interface MoneyImportCommitAccount {
  money_account: string
  account_id: number
  created: boolean
  created_count: number
  /** Ledger rows written for this account by the commit. */
  ledger_inserted_count: number
}

export interface MoneyImportSummary {
  created_count: number
  /** Total ledger rows written by the commit. */
  ledger_entries_inserted: number
  accounts: MoneyImportCommitAccount[]
}

export interface MoneyImportStatus {
  imported: boolean
  filename: string | null
  imported_at: string | null
  summary: MoneyImportSummary | null
}

// ---- cash flow forecast (feature #0027 / story #0028) ------------------------

export interface ForecastSpan {
  /** Inclusive start/end of the requested forecast span (ISO dates). */
  start: string
  end: string
}

export interface ForecastTransaction {
  /** One projected occurrence landing in the span (not entered/skipped). */
  item_id: number
  /**
   * 'bill' | 'deposit' (a recurring/schedule occurrence) or 'credit_payment'
   * (a synthetic credit-card statement payoff, display-only — no actions).
   */
  kind: RecurringKind | 'credit_payment'
  due_date: string
  projection_date: string
  /** Signed amount: bill negative, deposit positive (decimal string). */
  amount: string
  payee: string
  account_id: number
  account_name: string
}

export interface ForecastDailyBalance {
  date: string
  /** The account's forecast balance on this day (decimal string). */
  balance: string
}

export interface ForecastAccountSeries {
  account_id: number
  account_name: string
  /** 'bank' (checking/savings, a chart cash-flow line) or 'credit' (a card). */
  kind: AccountKind
  /** opening + posted ledger, i.e. the balance as of today (decimal string). */
  current_balance: string
  daily: ForecastDailyBalance[]
}

export interface ForecastResponse {
  span: ForecastSpan
  transactions: ForecastTransaction[]
  accounts: ForecastAccountSeries[]
}

// ---- AI Chat (feature #0044) --------------------------------------------------

/**
 * The two roles from `GET /api/identity` (feature #0183). Authorization only —
 * there is no login, no user record, and nothing about identity is persisted.
 */
export type Role = 'Admin' | 'ReadOnly'

export interface Identity {
  /**
   * Name to show in the title bar. When no identity was asserted it names the
   * configured anonymous role — `Anon Admin` by default, `Anon ReadOnly` where
   * the deployment set one (#0193).
   */
  display_name: string
  role: Role
  /** Whether the tailnet proxy asserted an identity at all. */
  asserted: boolean
}

/** The agent's one sandbox: local Pyodide, or a Pyvisor server; never off (#0419). */
export type SandboxBackend = 'pyodide' | 'pyvisor'

export interface SandboxBackendStatus {
  backend: SandboxBackend
  available: boolean
  unavailable_reason: string | null
  /** For pyodide: the local host that would run it (`electron` or `deno`). */
  host: string | null
}

export interface AgentToolSettings {
  query_financial_data_enabled: boolean
  query_financial_data_available: boolean
  query_financial_data_unavailable_reason: string | null
  /** The stored choice. */
  sandbox_backend: SandboxBackend
  /** What a turn uses: the choice when available, otherwise `off`. */
  sandbox_backend_effective: SandboxBackend
  sandbox_backends: SandboxBackendStatus[]
}

/** Which Settings tab a runtime-editable setting belongs on (#0200/#0201). */
export type SettingGroup = 'general' | 'ai' | 'advanced'

export type SettingKind =
  | 'text'
  | 'timezone'
  | 'integer'
  | 'decimal'
  | 'seconds'
  | 'boolean'
  | 'model'
  | 'effort'

/**
 * A value on the wire. Prices and durations arrive as strings so an exact
 * decimal never round-trips through a binary float.
 */
export type SettingValue = boolean | number | string

/**
 * One runtime-editable setting (#0198). The server sends the default and the
 * bounds with the value, so no control in the UI hardcodes either.
 */
export interface SettingDescriptor {
  name: string
  label: string
  group: SettingGroup
  kind: SettingKind
  value: SettingValue
  default: SettingValue
  help: string
  /** `file`: stored in the open database; `app`: the app-wide settings file (#0425). */
  scope: 'file' | 'app'
  units: string | null
  minimum: string | null
  maximum: string | null
  exclusive_minimum: boolean
  allow_empty: boolean
  /** What clearing the field means, when clearing it is meaningful. */
  empty_means: string | null
  /** Resolved for this requester, including role and desktop-only restrictions. */
  editable: boolean
  disabled_reason?: string | null
  write_gated: boolean
}

export interface ApplicationSettings {
  settings: SettingDescriptor[]
}

/** One model the Codex provider serves (#0330). `efforts` empty means unknown. */
export interface ModelOption {
  id: string
  display_name: string
  description: string | null
  efforts: string[]
  default_effort: string | null
}

/**
 * What the model and effort selects are filled from. `available` false means
 * the list could not be fetched; `problem` says why. Never carries a credential.
 */
export interface ModelCatalog {
  available: boolean
  source_kind?: 'codex' | 'custom'
  problem: string | null
  source: string | null
  /** What each empty model or effort setting sends; `null` is the provider's own. */
  defaults: Record<string, string | null>
  fallback_efforts: string[]
  models: ModelOption[]
}

export interface CodexStatus {
  state: 'signed_out' | 'pending' | 'signed_in' | 'failed'
  mode: 'none' | 'api_key' | 'chatgpt'
  reason: string | null
  code_expires_at: string | null
}

export interface CodexLogin {
  verification_url: string
  user_code: string
  expires_at: string
}

export type ModelWireApi = 'chat' | 'responses'

export interface ModelEndpoint {
  id: string
  name: string
  base_url: string
  wire_api: ModelWireApi
  models: Partial<Record<'chat', string>>
  efforts: Partial<Record<'chat', string>>
  token_configured: boolean
}

export type ModelEndpointInput = Omit<ModelEndpoint, 'id' | 'token_configured'>

export interface ModelSources {
  active_source: string
  endpoints: ModelEndpoint[]
}

/**
 * What a `model` or `effort` setting offers: a select over `options`, or —
 * when `unavailable` names a reason — a free-text field beside that reason.
 */
export interface SettingChoices {
  emptyLabel: string
  options: { value: string; label: string }[]
  unavailable: string | null
}

/** One row of the read-only System tab (#0202). Never carries a secret value. */
export interface SettingReport {
  name: string
  label: string
  group: string
  value: string | null
  source: string
  editable: boolean
  env_var: string | null
  note: string | null
  /** A retired variable the deployment still sets, shown as ignored. */
  ignored_env_value: string | null
}

export interface DerivedFact {
  name: string
  label: string
  value: string
  detail: string | null
}

export interface SystemConfiguration {
  settings: SettingReport[]
  derived: DerivedFact[]
}

/** One remembered fact (#0203). */
export interface AgentMemory {
  id: number
  content: string
  kind: string
  importance: number
  created_at: string
  origin_session_id: number | null
  origin_session_title: string | null
}

export interface MemoryPage {
  items: AgentMemory[]
  total: number
  limit: number
  offset: number
}

export type ChatRole = 'user' | 'assistant'

export interface AppliedToolPolicy {
  id: string
  service_id: string
  tool: string | null
  mode: 'always' | 'session'
  scope: 'durable' | 'session'
}

export interface ChatMcpApproval {
  id: string
  name: string
  tool?: string | null
}

export interface ChatSession {
  id: number
  title: string | null
  /** Per-session web-search toggle (AC.10). */
  search_enabled: boolean
  /** Whether the Codex provider has hosted search; when not, the toggle is inert (#0329). */
  search_available: boolean
  search_unavailable_reason: string | null
  /** Per-session data-tools toggle (agent reads/writes, default off). */
  tools_enabled: boolean
  created_at: string
  updated_at: string
  /** Persisted user + assistant messages in this conversation. */
  message_count?: number
}

export interface WebCitation {
  url: string
  title: string
  start_index: number
  end_index: number
}

/** A file the user attached to a chat (#0413). */
export interface ChatUpload {
  id: number
  session_id: number
  /** Null until the upload is sent with a message (#0414). */
  message_id: number | null
  /** The cleaned name, and the workspace path the agent sees. */
  name: string
  path: string
  media_type: string
  size_bytes: number
  sha256: string
  /** `ofx` when the Import action can take this file (#0417). */
  importable: string | null
  /** Whether the active sandbox can open it; on Pyvisor it cannot. */
  in_sandbox: boolean
  sandbox_notice: string | null
  /** For a statement: set when it was imported before (#0417). */
  import_warning?: string | null
  created_at: string
}

export interface ChatMessage {
  web_citations?: WebCitation[] | null
  /** Files sent with a user message (#0414). */
  uploads?: ChatUpload[]
  id: number
  turn_id?: number | null
  role: ChatRole
  content: string
  created_at: string
  activity?: ActivityEntry[] | null
  /**
   * Collapsed sub-turn bubbles collected live from `subturn_*` SSE frames
   * (#0053). These are the agent's working trail nested under the assistant
   * answer — never normal transcript rows, and never persisted server-side
   * as messages (the backend persists them as `activity` strings instead).
   */
  subTurns?: SubTurn[]
}

/**
 * One step of the agent's multi-turn working trail (#0053): rendered as a
 * collapsed, expandable step card beneath the assistant reply. `expanded` is
 * strictly UI state (always starts collapsed). `text` is the intermediate model
 * text streamed during the sub-turn (shown expanded) — not persisted server-side.
 */
export interface SubTurn {
  id: string
  title: string
  summary: string | null
  expanded: boolean
  text?: string | null
  tool?: string
  kind?: 'read' | 'write' | 'search' | 'page_read' | 'report'
  args?: Record<string, unknown>
}

export interface ActivityEntry {
  type: 'tool_result' | 'subturn' | 'provider_failure' | 'playbook_recalled'
  playbook_id?: string
  revision?: number
  scope?: string
  match?: string
  tool?: string
  kind?: 'read' | 'write' | 'search' | 'page_read' | 'report'
  ok?: boolean
  approved?: boolean
  policy?: AppliedToolPolicy | null
  decision?: string
  error?: string
  title?: string
  summary?: string
  text?: string
  args?: Record<string, unknown>
  /** Number of rows returned by a persisted SQL financial query. */
  query_result_rows?: number
  render_status?: string
}
