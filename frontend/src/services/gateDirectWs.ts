/**
 * 浏览器直连 Gate 官方永续合约 WebSocket 60fps 极速行情引擎。
 * 订阅：
 *   - futures.book_ticker（买一/卖一盘口极速推流，~150 tick/s，均间隔 ~6-10ms）
 *   - futures.trades（逐笔最新成交价）
 *   - futures.tickers（标记价与 24h 涨跌幅）
 *   - futures.ping / futures.pong（实测浏览器直连 Gate 的真实网络 RTT/2）
 * 通过 requestAnimationFrame 合成 60fps（16.6ms/帧）批量渲染，零中转、零掉帧。
 */

const GATE_WS_URL = 'wss://fx-ws.gateio.ws/v4/ws/usdt'
const CONTRACTS = ['BTC_USDT', 'ETH_USDT', 'SOL_USDT']
const CONTRACT_TO_PAIR: Record<string, string> = {
  BTC_USDT: 'BTC/USDT:USDT',
  ETH_USDT: 'ETH/USDT:USDT',
  SOL_USDT: 'SOL/USDT:USDT',
}

export interface DirectPairPatch {
  live?: number
  mid?: number
  mark?: number
  change_24h_pct?: number
  bid?: number
  bid_size?: number
  ask?: number
  ask_size?: number
  spread_bps?: number
  eventMs?: number
  rxPerf?: number
}

export interface DirectStreamStats {
  connected: boolean
  tickCount: number
  ticksPerSec: number
  avgGapMs: number | null
  oneWayMs: number | null
  lastTickPerf: number
  updatedAt: string
}

export type DirectBatchHandler = (
  patches: Record<string, DirectPairPatch>,
  stats: DirectStreamStats,
) => void

function formatClockMs(d: Date): string {
  const pad2 = (n: number) => String(n).padStart(2, '0')
  const pad3 = (n: number) => String(n).padStart(3, '0')
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}.${pad3(d.getMilliseconds())}`
}

export class GateDirectWsClient {
  private ws: WebSocket | null = null
  private reconnectTimer: number | null = null
  private pingTimer: number | null = null
  private rafId: number | null = null
  private stopped = true
  private backoffMs = 1000

  private pendingPatches: Record<string, DirectPairPatch> = {}
  private hasPending = false

  private connected = false
  private tickCount = 0
  private oneWayMs: number | null = null
  private lastTickPerf = 0
  private pingSentPerf = 0
  private recentTickTs: number[] = []
  private onBatch: DirectBatchHandler

  constructor(onBatch: DirectBatchHandler) {
    this.onBatch = onBatch
  }

  start(): void {
    if (!this.stopped) return
    this.stopped = false
    this.connect()
  }

  stop(): void {
    this.stopped = true
    this.connected = false
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    if (this.pingTimer !== null) {
      window.clearInterval(this.pingTimer)
      this.pingTimer = null
    }
    if (this.rafId !== null) {
      window.cancelAnimationFrame(this.rafId)
      this.rafId = null
    }
    if (this.ws) {
      this.ws.onopen = null
      this.ws.onmessage = null
      this.ws.onclose = null
      this.ws.onerror = null
      this.ws.close()
      this.ws = null
    }
  }

  private connect(): void {
    if (this.stopped) return
    try {
      const ws = new WebSocket(GATE_WS_URL)
      this.ws = ws

      ws.onopen = () => {
        if (this.stopped) {
          ws.close()
          return
        }
        this.connected = true
        this.backoffMs = 1000
        const nowSec = Math.floor(Date.now() / 1000)
        for (const channel of ['futures.book_ticker', 'futures.trades', 'futures.tickers']) {
          ws.send(
            JSON.stringify({
              time: nowSec,
              channel,
              event: 'subscribe',
              payload: CONTRACTS,
            }),
          )
        }
        this.sendPing()
        if (this.pingTimer !== null) window.clearInterval(this.pingTimer)
        this.pingTimer = window.setInterval(() => this.sendPing(), 10000)
        this.scheduleFlush()
      }

      ws.onmessage = (ev) => {
        if (typeof ev.data !== 'string') return
        let msg: any
        try {
          msg = JSON.parse(ev.data)
        } catch {
          return
        }
        if (msg.channel === 'futures.pong') {
          if (this.pingSentPerf > 0) {
            const rtt = performance.now() - this.pingSentPerf
            this.oneWayMs = Math.max(1, Math.round(rtt / 2))
            this.pingSentPerf = 0
            this.scheduleFlush()
          }
          return
        }
        if (msg.event !== 'update') return

        const channel = msg.channel
        const result = msg.result
        const items = Array.isArray(result) ? result : result ? [result] : []
        let dirty = false

        if (channel === 'futures.book_ticker') {
          const nowPerf = performance.now()
          for (const it of items) {
            const pair = CONTRACT_TO_PAIR[it.s]
            if (!pair) continue
            const bid = Number(it.b)
            const ask = Number(it.a)
            if (bid > 0 && ask > 0) {
              const mid = Math.round(((bid + ask) / 2) * 10000) / 10000
              const spreadBps = Math.round(((ask - bid) / mid) * 1000000) / 100
              const eventMs = Number(it.t || msg.time_ms || Date.now())
              const prev = this.pendingPatches[pair] || {}
              this.pendingPatches[pair] = {
                ...prev,
                bid,
                bid_size: Number(it.B || 0),
                ask,
                ask_size: Number(it.A || 0),
                mid,
                spread_bps: spreadBps,
                eventMs: Math.max(prev.eventMs || 0, eventMs),
                rxPerf: nowPerf,
              }
              dirty = true
            }
          }
        } else if (channel === 'futures.trades') {
          const nowPerf = performance.now()
          for (const it of items) {
            const pair = CONTRACT_TO_PAIR[it.contract]
            const px = Number(it.price)
            if (pair && px > 0) {
              const eventMs = Number(it.create_time_ms || msg.time_ms || Date.now())
              const prev = this.pendingPatches[pair] || {}
              this.pendingPatches[pair] = {
                ...prev,
                live: px,
                eventMs: Math.max(prev.eventMs || 0, eventMs),
                rxPerf: nowPerf,
              }
              dirty = true
            }
          }
        } else if (channel === 'futures.tickers') {
          // tickers 约 1 秒推一次且 last 滞后，仅更新标记价和 24h 涨跌幅，绝不覆盖实时 trades 最新价
          for (const it of items) {
            const pair = CONTRACT_TO_PAIR[it.contract]
            if (!pair) continue
            const patch: DirectPairPatch = { ...(this.pendingPatches[pair] || {}) }
            if (it.mark_price) patch.mark = Number(it.mark_price)
            if (it.change_percentage !== undefined) patch.change_24h_pct = Number(it.change_percentage)
            this.pendingPatches[pair] = patch
            dirty = true
          }
        }

        if (dirty) {
          this.tickCount += 1
          const nowPerf = performance.now()
          this.lastTickPerf = nowPerf
          this.recentTickTs.push(nowPerf)
          const cutoff = nowPerf - 2000
          while (this.recentTickTs.length > 0 && this.recentTickTs[0] < cutoff) {
            this.recentTickTs.shift()
          }
          this.hasPending = true
          this.scheduleFlush()
        }
      }

      ws.onclose = () => {
        this.connected = false
        if (this.pingTimer !== null) {
          window.clearInterval(this.pingTimer)
          this.pingTimer = null
        }
        this.scheduleFlush()
        if (!this.stopped) {
          const delay = this.backoffMs
          this.backoffMs = Math.min(this.backoffMs * 2, 15000)
          this.reconnectTimer = window.setTimeout(() => this.connect(), delay)
        }
      }

      ws.onerror = () => {
        this.connected = false
      }
    } catch {
      this.connected = false
    }
  }

  private sendPing(): void {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return
    this.pingSentPerf = performance.now()
    this.ws.send(JSON.stringify({ time: Math.floor(Date.now() / 1000), channel: 'futures.ping' }))
  }

  private scheduleFlush(): void {
    if (this.rafId !== null) return
    this.rafId = window.requestAnimationFrame(() => {
      this.rafId = null
      const patches = this.hasPending ? this.pendingPatches : {}
      this.pendingPatches = {}
      this.hasPending = false

      const nowPerf = performance.now()
      const cutoff = nowPerf - 2000
      while (this.recentTickTs.length > 0 && this.recentTickTs[0] < cutoff) {
        this.recentTickTs.shift()
      }
      const n = this.recentTickTs.length
      const spanSec = n >= 2 ? Math.max(0.25, (this.recentTickTs[n - 1] - this.recentTickTs[0]) / 1000) : 2.0
      const ticksPerSec = n >= 2 ? Math.round((n - 1) / spanSec) : 0
      const avgGapMs = ticksPerSec > 0 ? Math.round((1000 / ticksPerSec) * 10) / 10 : null

      this.onBatch(patches, {
        connected: this.connected,
        tickCount: this.tickCount,
        ticksPerSec,
        avgGapMs,
        oneWayMs: this.oneWayMs,
        lastTickPerf: this.lastTickPerf,
        updatedAt: this.connected ? formatClockMs(new Date()) : '',
      })
    })
  }
}
