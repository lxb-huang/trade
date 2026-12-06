import { defineStore } from 'pinia'
import { ref } from 'vue'
import {
  api,
  setUnauthorizedHandler,
  type ApiError,
  type AuthUserInfo,
  type MarketPairSnapshot,
  type OverviewPayload,
  type UnauthorizedEventPayload,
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

export interface SessionNotice {
  code: string
  detail: string
  kickedAt?: string | null
  kickedIp?: string | null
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
  const sessionNotice = ref<SessionNotice | null>(null)
  const directStream = ref<DirectStreamStats>({
    connected: false,
    tickCount: 0,
    ticksPerSec: 0,
    avgGapMs: null,
    oneWayMs: null,
    lastTickPerf: 0,
    updatedAt: '',
  })

  let ws: WebSocket | null = null
  let sessionWs: WebSocket | null = null
  let sessionReconnectTimer: number | null = null
  let kickAlertOpen = false
  let directClient: GateDirectWsClient | null = null
  let reconnectTimer: number | null = null
  let fallbackModeTimer: number | null = null
  let directWatchdogTimer: number | null = null
  let lastSentWsMode: 'sync' | 'full' | null = null
  let hadDirectConnection = false
  let overviewInFlight: Promise<void> | null = null
  const lastPrices: Record<string, number> = {}
  const lastTradePerf: Record<string, number> = {}
  const flashTimers: Record<string, number> = {}
  const directPairCache: Record<string, DirectPairPatch & { rxPerf: number; exchangeMs: number }> = {}

  const DIRECT_MAX_ONEWAY_MS = 250
  const DIRECT_STALE_MS = 1500
  const CACHE_EXPIRE_MS = 2000

  /** 判断浏览器直连 Gate WS 是否高速且鲜活（关 VPN 时若直连 Gate 延迟 >250ms 或断流 >1.5s，自动改由东京高速中继驱动） */
  function isDirectStreamFast(stats: DirectStreamStats = directStream.value): boolean {
    if (!stats.connected) return false
    if (stats.oneWayMs !== null && stats.oneWayMs > DIRECT_MAX_ONEWAY_MS) return false
    if (stats.lastTickPerf <= 0) return false
    return performance.now() - stats.lastTickPerf <= DIRECT_STALE_MS
  }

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
    const fastDirect = isDirectStreamFast(stats)
    directStream.value = fastDirect ? stats : { ...stats, updatedAt: '' }
    const patchEntries = Object.entries(patches)
    const nowPerf = performance.now()
    for (const [pair, patch] of patchEntries) {
      const prev = directPairCache[pair]
      directPairCache[pair] = {
        ...(prev || {}),
        ...patch,
        rxPerf: patch.rxPerf || nowPerf,
        exchangeMs: Math.max(prev?.exchangeMs || 0, patch.eventMs || 0),
      }
    }
    const data = overview.value
    if (!data || patchEntries.length === 0) return
    // 若当前由东京中继流驱动（例如关闭 VPN 后直连 Gate 延迟 >250ms），不让慢直连帧覆盖更鲜活的东京帧
    if (!fastDirect && lastSentWsMode === 'full') return

    const byPair: Record<string, MarketPairSnapshot> = {}
    let priceChanged = false
    const nextCandles: Record<string, LiveCandle> = { ...latestCandles.value }
    let candleUpdated = false

    for (const snap of data.market.pairs) {
      const patch = patches[snap.pair]
      if (patch) {
        if (patch.bid !== undefined) snap.bid = patch.bid
        if (patch.bid_size !== undefined) snap.bid_size = patch.bid_size
        if (patch.ask !== undefined) snap.ask = patch.ask
        if (patch.ask_size !== undefined) snap.ask_size = patch.ask_size
        if (patch.spread_bps !== undefined) snap.spread_bps = patch.spread_bps
        if (patch.mark !== undefined && patch.mark > 0) snap.mark = patch.mark
        if (patch.change_24h_pct !== undefined) snap.change_24h_pct = patch.change_24h_pct

        // 确定本帧最鲜活的盯市现价：优先逐笔成交价；若盘口买一/卖一已越过上一笔成交价或超过 250ms 无成交，立即按实时盘口中间价联动，杜绝滞后与脱节
        let nextLive: number | undefined
        if (patch.live !== undefined && patch.live > 0) {
          nextLive = patch.live
          lastTradePerf[snap.pair] = nowPerf
        }
        const curBid = patch.bid ?? snap.bid ?? 0
        const curAsk = patch.ask ?? snap.ask ?? 0
        if (curBid > 0 && curAsk > 0 && curBid < curAsk) {
          const mid = patch.mid ?? Math.round(((curBid + curAsk) / 2) * 10000) / 10000
          const candidate = nextLive ?? snap.live
          const outOfSpread = candidate <= 0 || candidate < curBid || candidate > curAsk
          const tradeQuiet = nextLive === undefined && nowPerf - (lastTradePerf[snap.pair] || 0) >= 250
          if (outOfSpread || tradeQuiet) {
            nextLive = mid
          }
        }

        if (nextLive !== undefined && nextLive > 0) {
          if (directPairCache[snap.pair]) {
            directPairCache[snap.pair].live = nextLive
          }
          if (snap.live !== nextLive) {
            triggerFlash(snap.pair, nextLive)
            priceChanged = true
          }
          snap.live = nextLive
          snap.atr_pct = (snap.atr / snap.live) * 100
          const span = Math.max(snap.ch_high_entry - snap.ch_low_entry, 1e-9)
          snap.pos_in_entry_pct = Math.max(0, Math.min(100, ((snap.live - snap.ch_low_entry) / span) * 100))
          snap.dist_short_pct = ((snap.ch_low_entry - snap.live) / snap.live) * 100
          snap.dist_long_pct = ((snap.ch_high_entry - snap.live) / snap.live) * 100

          const bar = nextCandles[snap.pair]
          if (bar) {
            nextCandles[snap.pair] = {
              ...bar,
              close: nextLive,
              high: Math.max(bar.high, nextLive),
              low: Math.min(bar.low, nextLive),
            }
            candleUpdated = true
          }
        }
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
    if (!isDirectStreamFast()) return incoming
    const nowPerf = performance.now()
    const serverMs = incoming.market.updated_ms || 0
    const byPair: Record<string, MarketPairSnapshot> = {}
    let patchedAnyPrice = false
    for (const snap of incoming.market.pairs) {
      const cached = directPairCache[snap.pair]
      const cacheFresh =
        cached &&
        nowPerf - cached.rxPerf <= CACHE_EXPIRE_MS &&
        !(serverMs > 0 && cached.exchangeMs > 0 && serverMs > cached.exchangeMs + 400)
      if (cacheFresh) {
        if (cached.bid !== undefined) snap.bid = cached.bid
        if (cached.bid_size !== undefined) snap.bid_size = cached.bid_size
        if (cached.ask !== undefined) snap.ask = cached.ask
        if (cached.ask_size !== undefined) snap.ask_size = cached.ask_size
        if (cached.spread_bps !== undefined) snap.spread_bps = cached.spread_bps
        if (cached.mark !== undefined && cached.mark > 0) snap.mark = cached.mark
        if (cached.change_24h_pct !== undefined) snap.change_24h_pct = cached.change_24h_pct

        let syncedLive = cached.live
        if (cached.bid && cached.ask && cached.bid < cached.ask) {
          const mid = cached.mid ?? Math.round(((cached.bid + cached.ask) / 2) * 10000) / 10000
          if (!syncedLive || syncedLive < cached.bid || syncedLive > cached.ask) {
            syncedLive = mid
          }
        }
        if (syncedLive !== undefined && syncedLive > 0) {
          snap.live = syncedLive
          patchedAnyPrice = true
          const span = Math.max(snap.ch_high_entry - snap.ch_low_entry, 1e-9)
          snap.atr_pct = (snap.atr / snap.live) * 100
          snap.pos_in_entry_pct = Math.max(0, Math.min(100, ((snap.live - snap.ch_low_entry) / span) * 100))
          snap.dist_short_pct = ((snap.ch_low_entry - snap.live) / snap.live) * 100
          snap.dist_long_pct = ((snap.ch_high_entry - snap.live) / snap.live) * 100
        }
      }
      byPair[snap.pair] = snap
    }
    if (patchedAnyPrice) {
      recomputePortfolioInPlace(incoming, byPair)
    }
    return incoming
  }

  function clearSessionNotice() {
    sessionNotice.value = null
  }

  function showKickAlertDialog(title: string, detail: string) {
    if (kickAlertOpen) return
    kickAlertOpen = true
    import('element-plus')
      .then(({ ElMessageBox }) =>
        ElMessageBox.alert(detail, title, {
          type: 'warning',
          confirmButtonText: '重新登录',
          closeOnClickModal: false,
          closeOnPressEscape: true,
        }),
      )
      .catch(() => {})
      .finally(() => {
        kickAlertOpen = false
      })
  }

  function handleSessionInvalidated(payload: UnauthorizedEventPayload = {}) {
    const wasAuthed = authenticated.value
    const code = payload.code || 'unauthenticated'
    const detail =
      payload.detail ||
      (code === 'session_kicked'
        ? '您的账号已在其他设备登录，当前会话已强制下线。'
        : '登录会话已失效，请重新登录。')

    disconnectWs()
    clearSessionState()

    if (
      code === 'session_kicked' ||
      (wasAuthed && (code === 'session_revoked' || code === 'account_disabled' || code === 'session_expired'))
    ) {
      sessionNotice.value = {
        code,
        detail,
        kickedAt: payload.kicked_at ?? null,
        kickedIp: payload.kicked_ip ?? null,
      }
    }

    if (wasAuthed && code === 'session_kicked') {
      showKickAlertDialog('异地登录下线通知', detail)
    } else if (wasAuthed && (code === 'session_revoked' || code === 'account_disabled')) {
      showKickAlertDialog('会话失效通知', detail)
    }
  }

  setUnauthorizedHandler((payload) => {
    handleSessionInvalidated(payload)
  })

  async function checkSession() {
    try {
      const res = await api.me()
      applySessionState(res)
      if (!res.authenticated && res.code === 'session_kicked') {
        sessionNotice.value = {
          code: res.code,
          detail: res.detail || '您的账号已在其他设备登录，当前会话已强制下线。',
          kickedAt: res.kicked_at ?? null,
          kickedIp: res.kicked_ip ?? null,
        }
      } else if (res.authenticated) {
        sessionNotice.value = null
      }
    } catch {
      clearSessionState()
    } finally {
      checkedAuth.value = true
    }
  }

  async function login(user: string, pass: string) {
    const res = await api.login(user, pass)
    sessionNotice.value = null
    kickAlertOpen = false
    applySessionState(res)
    if (hasPermission('overview:view')) {
      fetchOverview().catch(() => {})
      connectWs()
    } else {
      connectSessionWs()
    }
  }

  async function logout() {
    disconnectWs()
    sessionNotice.value = null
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
        const apiErr = err as ApiError
        if (apiErr.status === 401) {
          handleSessionInvalidated({
            code: apiErr.code,
            detail: apiErr.message,
            kicked_at: apiErr.kicked_at,
            kicked_ip: apiErr.kicked_ip,
          })
        } else if (apiErr.status === 403) {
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

  function disconnectSessionWs() {
    if (sessionReconnectTimer !== null) {
      window.clearTimeout(sessionReconnectTimer)
      sessionReconnectTimer = null
    }
    if (sessionWs) {
      sessionWs.onclose = null
      sessionWs.onmessage = null
      sessionWs.onerror = null
      sessionWs.close()
      sessionWs = null
    }
  }

  function connectSessionWs(force = false) {
    if (!authenticated.value || hasPermission('overview:view')) return
    if (
      !force &&
      sessionWs &&
      (sessionWs.readyState === WebSocket.CONNECTING || sessionWs.readyState === WebSocket.OPEN)
    ) {
      return
    }
    disconnectSessionWs()
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const url = `${proto}//${window.location.host}/ws/session`
    let opened = false
    const sock = new WebSocket(url)
    sessionWs = sock
    sock.onopen = () => {
      opened = true
    }
    sock.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data)
        if (msg.type === 'session_kicked') {
          handleSessionInvalidated(msg)
        }
      } catch {
        // ignore malformed frame
      }
    }
    sock.onclose = async (ev) => {
      if (sessionWs !== sock) return
      sessionWs = null
      if (ev.code === 4409) {
        const res = await api.me().catch(() => null)
        handleSessionInvalidated({
          code: res?.code || 'session_kicked',
          detail: res?.detail || '您的账号已在其他设备登录，当前会话已强制下线。',
          kicked_at: res?.kicked_at ?? null,
          kicked_ip: res?.kicked_ip ?? null,
        })
        return
      }
      if (ev.code === 4401) {
        handleSessionInvalidated({ code: 'session_revoked' })
        return
      }
      if (!opened && authenticated.value) {
        await checkSession()
      }
      if (authenticated.value && !hasPermission('overview:view')) {
        sessionReconnectTimer = window.setTimeout(() => connectSessionWs(true), 2500)
      }
    }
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
      syncBackendWsMode(isDirectStreamFast(stats))
    })
    directClient.start()

    // 2. 启动后台 /ws/live：若浏览器直连 Gate 高速稳定走 sync；若关闭 VPN 导致直连慢/断流（>250ms 或 1.2s 无帧），0ms 切东京 30fps 中继流
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const url = `${proto}//${window.location.host}/ws/live?mode=sync`
    let opened = false
    lastSentWsMode = 'sync'
    hadDirectConnection = false
    ws = new WebSocket(url)
    ws.onopen = () => {
      opened = true
      wsConnected.value = true
      if (isDirectStreamFast()) {
        syncBackendWsMode(true)
      } else {
        fallbackModeTimer = window.setTimeout(() => {
          fallbackModeTimer = null
          if (!isDirectStreamFast()) {
            syncBackendWsMode(false)
          }
        }, 1200)
      }
      if (directWatchdogTimer !== null) window.clearInterval(directWatchdogTimer)
      directWatchdogTimer = window.setInterval(() => {
        const fast = isDirectStreamFast()
        if (!fast && directStream.value.updatedAt) {
          directStream.value = { ...directStream.value, updatedAt: '' }
        }
        syncBackendWsMode(fast)
      }, 1000)
    }
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data)
        if (msg.type === 'session_kicked') {
          handleSessionInvalidated(msg)
          return
        }
        const fastDirect = isDirectStreamFast()
        if (msg.type === 'overview' && msg.data) {
          overview.value = mergeOverviewWithDirectCache(msg.data)
          if (msg.latest_candles) {
            const mergedCandles: Record<string, LiveCandle> = {}
            for (const [pair, bar] of Object.entries<LiveCandle>(msg.latest_candles)) {
              const cached = fastDirect ? directPairCache[pair] : undefined
              const cachedLive =
                cached && performance.now() - cached.rxPerf <= CACHE_EXPIRE_MS ? cached.live : undefined
              mergedCandles[pair] =
                cachedLive && cachedLive > 0
                  ? { ...bar, close: cachedLive, high: Math.max(bar.high, cachedLive), low: Math.min(bar.low, cachedLive) }
                  : bar
            }
            latestCandles.value = mergedCandles
          }
          if (!fastDirect) {
            recordPriceTicks(overview.value.market.pairs)
          }
        } else if (msg.type === 'tick' && msg.data && overview.value) {
          if (msg.data.latest_candles) {
            const mergedCandles: Record<string, LiveCandle> = {}
            for (const [pair, bar] of Object.entries<LiveCandle>(msg.data.latest_candles)) {
              const cached = fastDirect ? directPairCache[pair] : undefined
              const cachedLive =
                cached && performance.now() - cached.rxPerf <= CACHE_EXPIRE_MS ? cached.live : undefined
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
          if (!fastDirect) {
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
      if (ev.code === 4409) {
        const res = await api.me().catch(() => null)
        handleSessionInvalidated({
          code: res?.code || 'session_kicked',
          detail: res?.detail || '您的账号已在其他设备登录，当前会话已强制下线。',
          kicked_at: res?.kicked_at ?? null,
          kicked_ip: res?.kicked_ip ?? null,
        })
        return
      }
      if (ev.code === 4401) {
        handleSessionInvalidated({ code: 'session_revoked' })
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
    disconnectSessionWs()
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (fallbackModeTimer !== null) {
      window.clearTimeout(fallbackModeTimer)
      fallbackModeTimer = null
    }
    if (directWatchdogTimer !== null) {
      window.clearInterval(directWatchdogTimer)
      directWatchdogTimer = null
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
      lastTickPerf: 0,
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
    sessionNotice,
    directStream,
    hasPermission,
    hasAnyPermission,
    seedLatestCandle,
    clearSessionNotice,
    handleSessionInvalidated,
    checkSession,
    login,
    logout,
    fetchOverview,
    connectWs,
    connectSessionWs,
    disconnectWs,
  }
})
