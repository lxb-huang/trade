export interface AuthUserInfo {
  id: number
  username: string
  display_name: string
  role: string
  role_label: string
  is_superuser: boolean
  is_active: boolean
  permissions: string[]
  permission_count: number
  notes: string
  last_login_at: string | null
  last_login_ip: string | null
  created_by: string
  created_at: string
  updated_at: string
}

export interface AuthSessionResponse {
  authenticated: boolean
  username: string | null
  user: AuthUserInfo | null
  permissions: string[]
  is_superuser: boolean
  code?: string
  detail?: string
  kicked_at?: string | null
  kicked_ip?: string | null
  kicked_previous?: boolean
  previous_login_ip?: string | null
  previous_login_at?: string | null
}

export interface PermissionItem {
  code: string
  label: string
  type: 'module' | 'action'
  description: string
  depends_on: string | null
}

export interface PermissionModule {
  module: string
  label: string
  description: string
  permissions: PermissionItem[]
}

export interface RolePreset {
  code: string
  label: string
  description: string
  is_superuser: boolean
  permissions: string[]
}

export interface PermissionCatalog {
  modules: PermissionModule[]
  roles: RolePreset[]
  all_permissions: string[]
}

export interface UsersListResponse {
  storage_backend: string
  total: number
  filtered_total: number
  active_count: number
  superuser_count: number
  items: AuthUserInfo[]
}

export interface CreateUserPayload {
  username: string
  password: string
  display_name: string
  role: string
  is_superuser: boolean
  permissions: string[]
  is_active: boolean
  notes: string
}

export interface UpdateUserPayload {
  display_name?: string
  role?: string
  is_superuser?: boolean
  permissions?: string[]
  is_active?: boolean
  notes?: string
}

export interface OpenPosition {
  id: number
  pair: string
  symbol: string
  side: 'LONG' | 'SHORT'
  is_short: boolean
  open_date_utc: string
  open_rate: number
  current_rate: number
  mark_price: number
  price_move_pct: number
  amount: number
  stake_amount: number
  leverage: number
  notional_usdt: number
  fee_open?: number
  fee_close?: number
  funding_fees: number
  gross_unreal_usdt: number
  est_fees_usdt: number
  net_unreal_usdt: number
  roi_margin_pct: number
  stop_loss: number | null
  dist_to_stop_pct: number | null
  liquidation_price: number | null
  trend_exit_price: number | null
  trend_exit_rule: string
  enter_tag: string | null
}

export interface ClosedTrade {
  id: number
  pair: string
  side: 'LONG' | 'SHORT'
  open_date_utc: string
  close_date_utc: string | null
  open_rate: number
  close_rate: number | null
  stake_amount: number
  leverage: number
  profit_abs: number
  profit_pct: number
  funding_fees: number
  exit_reason: string
}

export interface MarketPairSnapshot {
  pair: string
  symbol: string
  live: number
  mark: number
  bid?: number | null
  bid_size?: number | null
  ask?: number | null
  ask_size?: number | null
  spread_bps?: number | null
  change_24h_pct: number | null
  atr: number
  atr_pct: number
  entry_period: number
  exit_period: number
  ch_low_entry: number
  ch_high_entry: number
  ch_low_exit: number
  ch_high_exit: number
  pos_in_entry_pct: number
  dist_short_pct: number
  dist_long_pct: number
  last_closed_utc: string
  last_closed_close: number
  signal: 'LONG' | 'SHORT' | 'NONE'
}

export interface OverviewPayload {
  portfolio: {
    initial_wallet: number
    realized_wallet: number
    realized_pnl: number
    unrealized_net: number
    unrealized_gross: number
    est_fees: number
    funding_fees: number
    estimated_equity: number
    total_return_pct: number
    used_margin: number
    free_margin: number
    total_notional: number
    open_count: number
    closed_count: number
    order_count: number
    open_positions: OpenPosition[]
    closed_trades: ClosedTrade[]
  }
  market: {
    updated_at: string | null
    updated_ms?: number | null
    age_seconds: number | null
    error: string | null
    stream?: {
      gate_ws_connected: boolean
      tick_count: number
      latency_ms: number | null
      net_rtt_ms?: number | null
      updated_at: string | null
      updated_ms: number
    } | null
    pairs: MarketPairSnapshot[]
  }
  services: {
    bot: {
      name: string
      running: boolean
      pids: (number | string)[]
      latest_heartbeat: string | null
      error_count: number
      warning_count: number
      line_count: number
    }
    monitor: {
      name: string
      running: boolean
      pids: (number | string)[]
      latest_sent: string | null
      error_count: number
      line_count: number
    }
  }
  config_summary: {
    strategy: string
    timeframe: string
    dry_run: boolean
    turtle_p5: TurtleP5Params
  }
}

export interface TurtleP5Params {
  channel_entry_period: number
  channel_exit_period: number
  portfolio_cap: number
  risk_fraction: number
  max_notional_fraction: number
  max_total_notional_fraction: number
  research_leverage: number
  compound_wallet: boolean
}

export interface ChartPayload {
  pair: string
  entry_period: number
  exit_period: number
  candles: Array<{ time: number; open: number; high: number; low: number; close: number }>
  entry_upper: Array<{ time: number; value: number }>
  entry_lower: Array<{ time: number; value: number }>
  exit_upper: Array<{ time: number; value: number }>
  exit_lower: Array<{ time: number; value: number }>
  snapshot: MarketPairSnapshot | null
  position: OpenPosition | null
}

export interface OrderBookLevel {
  price: number
  size: number
  base_qty: number
  notional_usdt: number
  cum_base: number
  cum_usdt: number
  depth_pct: number
}

export interface OrderBookSlippageEstimate {
  side: 'buy' | 'sell' | string
  target_notional_usdt: number
  filled_usdt: number
  filled_base: number
  filled_contracts: number
  vwap: number
  best_price: number
  worst_price: number
  mid_price: number
  slippage_vs_mid_bps: number
  slippage_vs_best_bps: number
  levels_consumed: number
  fully_filled: boolean
}

export interface OrderBookLatencyMetrics {
  last_oneway_ms: number | null
  p50_oneway_ms: number | null
  p99_oneway_ms: number | null
  min_oneway_ms: number | null
  last_apply_us: number
  p99_apply_us: number
  ws_rtt_ms: number | null
  server_read_us: number
  age_ms: number
  updates_total: number
  updates_per_sec: number
  gap_resyncs: number
  crossed_resyncs: number
}

export interface OrderBookSnapshot {
  contract: string
  symbol: string
  pair: string
  quanto_multiplier: number
  levels_configured: number
  depth_returned: number
  synced: boolean
  ws_connected: boolean
  healthy: boolean
  stale: boolean
  stale_reason: string | null
  last_update_id: number
  exchange_ts_ms: number
  local_rx_ms: number
  best_bid: number
  best_bid_size: number
  best_ask: number
  best_ask_size: number
  mid_price: number
  spread_abs: number
  spread_bps: number
  obi_5: number
  obi_20: number
  bid_depth_usdt_20: number
  ask_depth_usdt_20: number
  bids: OrderBookLevel[]
  asks: OrderBookLevel[]
  slippage_presets: OrderBookSlippageEstimate[]
  latency: OrderBookLatencyMetrics
}

export interface OrderBookHealthResponse {
  ok: boolean
  available: boolean
  engine: string
  ws_connected: boolean
  ws_rtt_ms?: number | null
  levels_configured?: number
  uptime_sec?: number
  all_healthy: boolean
  error?: string
  contracts: Array<{
    contract: string
    symbol: string
    synced: boolean
    healthy: boolean
    stale: boolean
    best_bid: number
    best_ask: number
    spread_bps: number
    obi_5: number
    obi_20: number
    bid_levels: number
    ask_levels: number
    age_ms: number
    p50_oneway_ms: number | null
    p99_oneway_ms: number | null
    p99_apply_us: number
    updates_per_sec: number
    gap_resyncs: number
    crossed_resyncs: number
  }>
}

export interface ApiError extends Error {
  status?: number
  code?: string
  kicked_at?: string | null
  kicked_ip?: string | null
}

export interface UnauthorizedEventPayload {
  code?: string
  detail?: string
  kicked_at?: string | null
  kicked_ip?: string | null
}

let unauthorizedHandler: ((payload: UnauthorizedEventPayload) => void) | null = null

export function setUnauthorizedHandler(handler: ((payload: UnauthorizedEventPayload) => void) | null): void {
  unauthorizedHandler = handler
}

async function request<T>(url: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch(url, {
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
    ...options,
  })
  const text = await res.text()
  const data = text ? JSON.parse(text) : {}
  if (!res.ok) {
    const err = new Error(data.detail || `请求失败 (${res.status})`) as ApiError
    err.status = res.status
    err.code = data.code
    err.kicked_at = data.kicked_at ?? null
    err.kicked_ip = data.kicked_ip ?? null
    if (res.status === 401 && !url.startsWith('/api/auth/login') && unauthorizedHandler) {
      unauthorizedHandler({
        code: data.code,
        detail: data.detail,
        kicked_at: data.kicked_at ?? null,
        kicked_ip: data.kicked_ip ?? null,
      })
    }
    throw err
  }
  return data as T
}

export interface BacktestRunItem {
  id: number
  run_key: string
  name: string
  strategy: string
  exchange: string
  timeframe: string
  timerange: string
  source: 'seed_baseline' | 'dashboard_run' | 'cli_import' | string
  status: 'running' | 'completed' | 'failed'
  params: Record<string, any>
  net_return_pct: number | null
  net_usdt: number | null
  max_dd_pct: number | null
  return_dd_ratio: number | null
  profit_factor: number | null
  win_rate_pct: number | null
  trades_count: number | null
  peak_positions: number | null
  error_message: string | null
  notes: string
  created_by: string
  created_at: string
  finished_at: string | null
  duration_sec: number | null
  has_charts: boolean
}

export interface BacktestRunDetail extends BacktestRunItem {
  detail: {
    starting_balance_usdt?: number
    final_balance_usdt?: number
    wins?: number
    losses?: number
    trading_fees_usdt?: number
    funding_fees_usdt?: number
    per_pair?: Array<{ pair: string; trades: number; net_usdt: number; win_rate_pct: number }>
    monthly_closed_pnl?: Array<{ month: string; trades: number; net_usdt: number }>
    trades_preview?: Array<{
      pair: string
      side: string
      open_date: string
      close_date: string
      open_rate: number
      close_rate: number
      stake_amount: number
      profit_abs: number
      profit_pct: number
      exit_reason: string
    }>
    log_tail?: string[]
    windows?: Record<string, any>
  }
}

export interface BacktestRunCreatePayload {
  name: string
  strategy: string
  start_date: string
  end_date: string
  channel_entry_period: number
  channel_exit_period: number
  portfolio_cap: number
  risk_fraction: number
  max_notional_fraction: number
  max_total_notional_fraction: number
  research_leverage: number
  compound_wallet: boolean
  fee: number
  starting_balance: number
  auto_download_data: boolean
  notes: string
}

export const api = {
  me: () => request<AuthSessionResponse>('/api/auth/me'),
  login: (username: string, password: string) =>
    request<AuthSessionResponse>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }),
  logout: () => request<{ authenticated: boolean }>('/api/auth/logout', { method: 'POST' }),
  changePassword: (old_password: string, new_password: string) =>
    request<{ ok: boolean; message: string }>('/api/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({ old_password, new_password }),
    }),
  permissions: () => request<PermissionCatalog>('/api/permissions'),
  users: (params?: { keyword?: string; role?: string; status?: string }) => {
    const q = new URLSearchParams()
    if (params?.keyword) q.set('keyword', params.keyword)
    if (params?.role) q.set('role', params.role)
    if (params?.status) q.set('status', params.status)
    const qs = q.toString()
    return request<UsersListResponse>(`/api/users${qs ? `?${qs}` : ''}`)
  },
  createUser: (payload: CreateUserPayload) =>
    request<AuthUserInfo>('/api/users', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateUser: (userId: number, payload: UpdateUserPayload) =>
    request<AuthUserInfo>(`/api/users/${userId}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  updateUserPermissions: (
    userId: number,
    payload: { role: string; is_superuser: boolean; permissions: string[] },
  ) =>
    request<AuthUserInfo>(`/api/users/${userId}/permissions`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  resetUserPassword: (userId: number, new_password: string) =>
    request<{ ok: boolean; user: AuthUserInfo; message: string }>(`/api/users/${userId}/reset-password`, {
      method: 'POST',
      body: JSON.stringify({ new_password }),
    }),
  deleteUser: (userId: number) =>
    request<{ ok: boolean; deleted_id: number; username: string }>(`/api/users/${userId}`, {
      method: 'DELETE',
    }),
  overview: () => request<OverviewPayload>('/api/overview'),
  refreshMarket: () => request<{ ok: boolean; updated_at: string }>('/api/market/refresh', { method: 'POST' }),
  chart: (symbol: string) => request<ChartPayload>(`/api/charts/${encodeURIComponent(symbol)}`),
  orderbookHealth: () => request<OrderBookHealthResponse>('/api/orderbooks/health'),
  orderbook: (symbol: string, depth = 20) =>
    request<OrderBookSnapshot>(`/api/orderbook/${encodeURIComponent(symbol)}?depth=${depth}`),
  orderbookSlippage: (symbol: string, side: 'buy' | 'sell', notional: number) =>
    request<{
      contract: string
      healthy: boolean
      age_ms: number
      server_read_us: number
      estimate: OrderBookSlippageEstimate
    }>(`/api/orderbook/${encodeURIComponent(symbol)}/slippage?side=${side}&notional=${notional}`),
  backtests: () => request<any>('/api/backtests'),
  backtestRuns: (params?: { strategy?: string; status?: string; keyword?: string; limit?: number }) => {
    const q = new URLSearchParams()
    if (params?.strategy) q.set('strategy', params.strategy)
    if (params?.status) q.set('status', params.status)
    if (params?.keyword) q.set('keyword', params.keyword)
    if (params?.limit) q.set('limit', String(params.limit))
    const qs = q.toString()
    return request<{ storage_backend: string; total: number; running_id: number | null; items: BacktestRunItem[] }>(
      `/api/backtests/runs${qs ? `?${qs}` : ''}`,
    )
  },
  backtestRunDetail: (runId: number) => request<BacktestRunDetail>(`/api/backtests/runs/${runId}`),
  createBacktestRun: (payload: BacktestRunCreatePayload) =>
    request<BacktestRunDetail>('/api/backtests/runs', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  deleteBacktestRun: (runId: number) =>
    request<{ ok: boolean; deleted_id: number; name: string }>(`/api/backtests/runs/${runId}`, {
      method: 'DELETE',
    }),
  logs: (params: { source: 'bot' | 'monitor'; limit: number; hide_heartbeat: boolean; level: string; keyword: string }) => {
    const q = new URLSearchParams({
      source: params.source,
      limit: String(params.limit),
      hide_heartbeat: String(params.hide_heartbeat),
      level: params.level,
      keyword: params.keyword,
    })
    return request<{ source: string; file: string; total_lines: number; matched_lines: number; lines: string[] }>(
      `/api/logs?${q.toString()}`,
    )
  },
  config: () =>
    request<{
      p5: any
      smtp: any
      services: OverviewPayload['services']
      audits: any[]
      can_view_audits: boolean
    }>('/api/config'),
  updateP5Config: (params: TurtleP5Params) =>
    request<{ ok: boolean; p5: any; note: string }>('/api/config/p5', {
      method: 'PUT',
      body: JSON.stringify(params),
    }),
  controlService: (
    target: 'bot' | 'monitor',
    action: 'start' | 'stop' | 'restart',
    opts?: { routine_minutes?: number; check_seconds?: number },
  ) =>
    request<{ ok: boolean; result: any; services: OverviewPayload['services'] }>(
      `/api/services/${target}/${action}`,
      {
        method: 'POST',
        body: JSON.stringify(opts || {}),
      },
    ),
  sendTestEmail: () => request<{ ok: boolean; output: string[] }>('/api/monitor/test-email', { method: 'POST' }),
}

export function formatNumber(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '--'
  return v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function formatSigned(v: number | null | undefined, digits = 2, suffix = ''): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '--'
  const sign = v > 0 ? '+' : ''
  return `${sign}${formatNumber(v, digits)}${suffix}`
}
