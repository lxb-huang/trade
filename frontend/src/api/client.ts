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

export interface ApiError extends Error {
  status?: number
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
    throw err
  }
  return data as T
}

export const api = {
  me: () => request<{ authenticated: boolean; username: string | null }>('/api/auth/me'),
  login: (username: string, password: string) =>
    request<{ authenticated: boolean; username: string }>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }),
  logout: () => request<{ authenticated: boolean }>('/api/auth/logout', { method: 'POST' }),
  changePassword: (old_password: string, new_password: string) =>
    request<{ ok: boolean; message: string }>('/api/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({ old_password, new_password }),
    }),
  overview: () => request<OverviewPayload>('/api/overview'),
  refreshMarket: () => request<{ ok: boolean; updated_at: string }>('/api/market/refresh', { method: 'POST' }),
  chart: (symbol: string) => request<ChartPayload>(`/api/charts/${encodeURIComponent(symbol)}`),
  backtests: () => request<any>('/api/backtests'),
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
  config: () => request<{ p5: any; smtp: any; audits: any[] }>('/api/config'),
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
