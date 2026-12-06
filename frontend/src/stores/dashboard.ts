import { defineStore } from 'pinia'
import { ref } from 'vue'
import {
  api,
  type ApiError,
  type AuthUserInfo,
  type MarketPairSnapshot,
  type OverviewPayload,
} from '../api/client'
import {
  GateDirectWsClient,
  type DirectPairPatch,
  type DirectStreamStats,
} from '../services/gateDirectWs'

export interface LiveCandle {
  time: number
  open: number
  high: number
  low: number
  close: number
}

function round2(n: number): number {
  return Math.round(n * 100) / 100
}

export const useDashboardStore = defineStore('dashboard', () => {
  const checkedAuth = ref(false)
  const authenticated = ref(false)
  const username = ref<string | null>(null)
  const currentUser = ref<AuthUserInfo | null>(null)
  const permissions = ref<string[]>([])
  const isSuperuser = ref(false)
  const overview = ref<OverviewPayload | null>(null)
  const wsConnected = ref(false)
  const loadingOverview = ref(false)
  const priceFlash = ref<Record<string, 'up' | 'down' | ''>>({})
  const latestCandles = ref<Record<string, LiveCandle>>({})
  const directStream = ref<DirectStreamStats>({
    connected: false,
    tickCount: 0,
    ticksPerSec: 0,
    avgGapMs: null,
    oneWayMs: null,
    updatedAt: '',
  })

  let ws: WebSocket | null = null
  let directClient: GateDirectWsClient | null = null
  let reconnectTimer: number | null = null
  let fallbackModeTimer: number | null = null
  let lastSentWsMode: 'sync' | 'full' | null = null
  let hadDirectConnection = false
  let overviewInFlight: Promise<void> | null = null
  const lastPrices: Record<string, number> = {}
  const flashTimers: Record<string, number> = {}
  const directPairCache: Record<string, DirectPairPatch> = {}

  function hasPermission(code: string): boolean {
    if (!authenticated.value) return false
    if (isSuperuser.value) return true
    return permissions.value.includes(code)
  }

  function hasAnyPermission(codes: string[]): boolean {
    return codes.some((c) => hasPermission(c))
  }

  function applySessionState(res: {
    authenticated: boolean
    username: string | null
    user?: AuthUserInfo | null
    permissions?: string[]
    is_superuser?: boolean
  }) {
    authenticated.value = res.authenticated
    username.value = res.username
    currentUser.value = res.user ?? null
    permissions.value = res.permissions ?? res.user?.permissions ?? []
    isSuperuser.value = Boolean(res.is_superuser ?? res.user?.is_superuser)
  }

  function clearSessionState() {
    authenticated.value = false
    username.value = null
    currentUser.value = null
    permissions.value = []
    isSuperuser.value = false
    overview.value = null
  }

  function triggerFlash(pair: string, nextLive: number) {
    const prev = lastPrices[pair]
    if (prev !== undefined && prev !== nextLive) {
      const dir = nextLive > prev ? 'up' : 'down'
      priceFlash.value = { ...priceFlash.value, [pair]: dir }
      if (flashTimers[pair]) window.clearTimeout(flashTimers[pair])
      flashTimers[pair] = window.setTimeout(() => {
        priceFlash.value = { ...priceFlash.value, [pair]: '' }
      }, 220)
    }
    lastPrices[pair] = nextLive
  }

  function recordPriceTicks(pairs: MarketPairSnapshot[]) {
    for (const p of pairs) {
      triggerFlash(p.pair, p.live)
    }
  }

  function recomputePortfolioInPlace(data: OverviewPayload, priceByPair: Record<string, MarketPairSnapshot>) {
    const pf = data.portfolio
    let totGross = 0
    let totFees = 0
    let totNet = 0

    for (const pos of pf.open_positions) {
      const snap = priceByPair[pos.pair]
      if (!snap) continue
      const curPx = snap.live
      const dir = pos.is_short ? -1 : 1
      const feeOpen = pos.fee_open ?? 0.00075
      const feeClose = pos.fee_close ?? 0.00075
      const gross = dir * pos.amount * (curPx - pos.open_rate)
      const estFees = pos.amount * (pos.open_rate * feeOpen + curPx * feeClose)
      const net = gross - estFees + pos.funding_fees

      pos.current_rate = curPx
      pos.mark_price = snap.mark
      pos.price_move_pct = round2((dir * (curPx - pos.open_rate)) / pos.open_rate * 100)
      pos.gross_unreal_usdt = round2(gross)
      pos.est_fees_usdt = round2(estFees)
      pos.net_unreal_usdt = round2(net)
      pos.roi_margin_pct = pos.stake_amount > 0 ? round2((net / pos.stake_amount) * 100) : 0
      if (pos.stop_loss) {
        pos.dist_to_stop_pct = round2((dir * (curPx - pos.stop_loss)) / curPx * 100)
      }

      totGross += gross
      totFees += estFees
      totNet += net
    }

    const estEquity = pf.realized_wallet + totNet
    pf.unrealized_gross = round2(totGross)
    pf.est_fees = round2(totFees)
    pf.unrealized_net = round2(totNet)
    pf.estimated_equity = round2(estEquity)
    pf.total_return_pct = pf.initial_wallet > 0 ? round2(((estEquity - pf.initial_wallet) / pf.initial_wallet) * 100) : 0
  }

  function applyDirectPatches(patches: Record<string, DirectPairPatch>, stats: DirectStreamStats) {
    directStream.value = stats
    const patchEntries = Object.entries(patches)
    for (const [pair, patch] of patchEntries) {
      directPairCache[pair] = { ...(directPairCache[pair] || {}), ...patch }
    }
    const data = overview.value
    if (!data || patchEntries.length === 0) return

    const byPair: Record<string, MarketPairSnapshot> = {}
    let priceChanged = false
    const nextCandles: Record<string, LiveCandle> = { ...latestCandles.value }
    let candleUpdated = false

    for (const snap of data.market.pairs) {
      const patch = patches[snap.pair]
      if (patch) {
        if (patch.live !== undefined && patch.live > 0) {
          if (snap.live !== patch.live) {
            triggerFlash(snap.pair, patch.live)
            priceChanged = true
          }
          snap.live = patch.live
          if (snap.live > 0) {
            snap.atr_pct = (snap.atr / snap.live) * 100
            const span = Math.max(snap.ch_high_entry - snap.ch_low_entry, 1e-9)
            snap.pos_in_entry_pct = Math.max(0, Math.min(100, ((snap.live - snap.ch_low_entry) / span) * 100))
            snap.dist_short_pct = ((snap.ch_low_entry - snap.live) / snap.live) * 100
            snap.dist_long_pct = ((snap.ch_high_entry - snap.live) / snap.live) * 100
          }
          const bar = nextCandles[snap.pair]
          if (bar) {
            nextCandles[snap.pair] = {
              ...bar,
              close: patch.live,
              high: Math.max(bar.high, patch.live),
              low: Math.min(bar.low, patch.live),
            }
            candleUpdated = true
          }
        }
        if (patch.mark !== undefined && patch.mark > 0) snap.mark = patch.mark
        if (patch.change_24h_pct !== undefined) snap.change_24h_pct = patch.change_24h_pct
        if (patch.bid !== undefined) snap.bid = patch.bid
        if (patch.bid_size !== undefined) snap.bid_size = patch.bid_size
        if (patch.ask !== undefined) snap.ask = patch.ask
        if (patch.ask_size !== undefined) snap.ask_size = patch.ask_size
        if (patch.spread_bps !== undefined) snap.spread_bps = patch.spread_bps
      }
      byPair[snap.pair] = snap
    }

    if (priceChanged) {
      recomputePortfolioInPlace(data, byPair)
    }
    if (candleUpdated) {
      latestCandles.value = nextCandles
    }
  }

  function mergeOverviewWithDirectCache(incoming: OverviewPayload): OverviewPayload {
    if (!directStream.value.connected) return incoming
    const byPair: Record<string, MarketPairSnapshot> = {}
    let patchedAnyPrice = false
    for (const snap of incoming.market.pairs) {
      const cached = directPairCache[snap.pair]
      if (cached) {
        if (cached.live !== undefined && cached.live > 0) {
          snap.live = cached.live
          patchedAnyPrice = true
          const span = Math.max(snap.ch_high_entry - snap.ch_low_entry, 1e-9)
          snap.atr_pct = (snap.atr / snap.live) * 100
          snap.pos_in_entry_pct = Math.max(0, Math.min(100, ((snap.live - snap.ch_low_entry) / span) * 100))
          snap.dist_short_pct = ((snap.ch_low_entry - snap.live) / snap.live) * 100
          snap.dist_long_pct = ((snap.ch_high_entry - snap.live) / snap.live) * 100
        }
        if (cached.mark !== undefined && cached.mark > 0) snap.mark = cached.mark
        if (cached.change_24h_pct !== undefined) snap.change_24h_pct = cached.change_24h_pct
        if (cached.bid !== undefined) snap.bid = cached.bid
        if (cached.bid_size !== undefined) snap.bid_size = cached.bid_size
        if (cached.ask !== undefined) snap.ask = cached.ask
        if (cached.ask_size !== undefined) snap.ask_size = cached.ask_size
        if (cached.spread_bps !== undefined) snap.spread_bps = cached.spread_bps
      }
      byPair[snap.pair] = snap
    }
    if (patchedAnyPrice) {
      recomputePortfolioInPlace(incoming, byPair)
    }
    return incoming
  }

  async function checkSession() {
    try {
      const res = await api.me()
      applySessionState(res)
    } catch {
      clearSessionState()
    } finally {
      checkedAuth.value = true
    }
  }

  async function login(user: string, pass: string) {
    const res = await api.login(user, pass)
    applySessionState(res)
    if (hasPermission('overview:view')) {
      fetchOverview().catch(() => {})
      connectWs()
    }
  }

  async function logout() {
    disconnectWs()
    try {
      await api.logout()
    } finally {
      clearSessionState()
    }
  }

  async function fetchOverview() {
    if (!hasPermission('overview:view')) {
      overview.value = null
      return
    }
    if (overviewInFlight) return overviewInFlight
    loadingOverview.value = true
    overviewInFlight = (async () => {
      try {
        const data = await api.overview()
        overview.value = mergeOverviewWithDirectCache(data)
        recordPriceTicks(overview.value.market.pairs)
      } catch (err) {
        const status = (err as ApiError).status
        if (status === 401) {
          clearSessionState()
          disconnectWs()
        } else if (status === 403) {
          overview.value = null
          disconnectWs()
          return
        }
        throw err
      } finally {
        loadingOverview.value = false
        overviewInFlight = null
      }
    })()
    return overviewInFlight
  }

  function syncBackendWsMode(directUp: boolean) {
    if (directUp) {
      hadDirectConnection = true
      if (fallbackModeTimer !== null) {
        window.clearTimeout(fallbackModeTimer)
        fallbackModeTimer = null
      }
    }
    if (!ws || ws.readyState !== WebSocket.OPEN) return
    // 首连 2 秒内等待直连 Gate WS 握手完成，避免无谓切到 full 浪费流量；若直连曾联通后断开，则立即切 full 兜底
    if (!directUp && !hadDirectConnection && fallbackModeTimer !== null) return
    const nextMode = directUp ? 'sync' : 'full'
    if (lastSentWsMode === nextMode) return
    lastSentWsMode = nextMode
    try {
      ws.send(JSON.stringify({ type: 'mode', mode: nextMode }))
    } catch {
      // ignore send race
    }
  }

  function connectWs(force = false) {
    if (!authenticated.value || !hasPermission('overview:view')) return
    if (
      !force &&
      ws &&
      (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)
    ) {
      return
    }
    disconnectWs()

    // 1. 启动浏览器直连 Gate 永续 WebSocket（60fps requestAnimationFrame 零中转极速行情）
    directClient = new GateDirectWsClient((patches, stats) => {
      applyDirectPatches(patches, stats)
      syncBackendWsMode(stats.connected)
    })
    directClient.start()

    // 2. 启动后台 /ws/live：默认 sync 模式（仅每 3 秒同步持仓/进程心跳，不发冗余 30fps 流量抢占代理带宽）；直连断开或 2s 未连通时自动切 full 兜底
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const url = `${proto}//${window.location.host}/ws/live?mode=sync`
    let opened = false
    lastSentWsMode = 'sync'
    hadDirectConnection = false
    ws = new WebSocket(url)
    ws.onopen = () => {
      opened = true
      wsConnected.value = true
      if (directStream.value.connected) {
        syncBackendWsMode(true)
      } else {
        fallbackModeTimer = window.setTimeout(() => {
          fallbackModeTimer = null
          if (!directStream.value.connected) {
            syncBackendWsMode(false)
          }
        }, 2000)
      }
    }
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data)
        if (msg.type === 'overview' && msg.data) {
          overview.value = mergeOverviewWithDirectCache(msg.data)
          if (msg.latest_candles) {
            const mergedCandles: Record<string, LiveCandle> = {}
            for (const [pair, bar] of Object.entries<LiveCandle>(msg.latest_candles)) {
              const cachedLive = directStream.value.connected ? directPairCache[pair]?.live : undefined
              mergedCandles[pair] =
                cachedLive && cachedLive > 0
                  ? { ...bar, close: cachedLive, high: Math.max(bar.high, cachedLive), low: Math.min(bar.low, cachedLive) }
                  : bar
            }
            latestCandles.value = mergedCandles
          }
          if (!directStream.value.connected) {
            recordPriceTicks(overview.value.market.pairs)
          }
        } else if (msg.type === 'tick' && msg.data && overview.value) {
          if (msg.data.latest_candles) {
            const mergedCandles: Record<string, LiveCandle> = {}
            for (const [pair, bar] of Object.entries<LiveCandle>(msg.data.latest_candles)) {
              const cachedLive = directStream.value.connected ? directPairCache[pair]?.live : undefined
              if (cachedLive && cachedLive > 0) {
                mergedCandles[pair] = {
                  ...bar,
                  close: cachedLive,
                  high: Math.max(bar.high, cachedLive),
                  low: Math.min(bar.low, cachedLive),
                }
              } else {
                mergedCandles[pair] = bar
              }
            }
            latestCandles.value = mergedCandles
          }
          if (!directStream.value.connected) {
            overview.value = {
              ...overview.value,
              portfolio: msg.data.portfolio,
              market: msg.data.market,
            }
            recordPriceTicks(msg.data.market.pairs)
          } else {
            overview.value.market.stream = msg.data.market.stream
          }
        }
      } catch {
        // ignore malformed frame
      }
    }
    ws.onclose = async (ev) => {
      wsConnected.value = false
      if (ev.code === 4401) {
        clearSessionState()
        return
      }
      if (ev.code === 4403) {
        disconnectWs()
        return
      }
      if (!opened && authenticated.value) {
        await checkSession()
      }
      if (authenticated.value && hasPermission('overview:view')) {
        reconnectTimer = window.setTimeout(() => connectWs(true), 2500)
      }
    }
    ws.onerror = () => {
      wsConnected.value = false
    }
  }

  function disconnectWs() {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (fallbackModeTimer !== null) {
      window.clearTimeout(fallbackModeTimer)
      fallbackModeTimer = null
    }
    lastSentWsMode = null
    hadDirectConnection = false
    if (directClient) {
      directClient.stop()
      directClient = null
    }
    directStream.value = {
      connected: false,
      tickCount: 0,
      ticksPerSec: 0,
      avgGapMs: null,
      oneWayMs: null,
      updatedAt: '',
    }
    if (ws) {
      ws.onclose = null
      ws.close()
      ws = null
    }
    wsConnected.value = false
  }

  function seedLatestCandle(pair: string, bar: LiveCandle) {
    const cachedLive = directStream.value.connected ? directPairCache[pair]?.live : undefined
    const seeded: LiveCandle =
      cachedLive && cachedLive > 0
        ? {
            ...bar,
            close: cachedLive,
            high: Math.max(bar.high, cachedLive),
            low: Math.min(bar.low, cachedLive),
          }
        : { ...bar }
    latestCandles.value = { ...latestCandles.value, [pair]: seeded }
  }

  return {
    checkedAuth,
    authenticated,
    username,
    currentUser,
    permissions,
    isSuperuser,
    overview,
    wsConnected,
    loadingOverview,
    priceFlash,
    latestCandles,
    directStream,
    hasPermission,
    hasAnyPermission,
    seedLatestCandle,
    checkSession,
    login,
    logout,
    fetchOverview,
    connectWs,
    disconnectWs,
  }
})
