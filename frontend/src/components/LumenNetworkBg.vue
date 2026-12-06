<template>
  <div class="lumen-root" :class="{ 'lumen-hide-cursor': cursorHidden }">
    <canvas ref="canvasRef" id="c"></canvas>
    <div ref="grainRef" id="grain"></div>
    <div id="vig"></div>

    <div class="hud tl">
      <div class="brand">PELAGO</div>
      <div class="tag">成功的交易者只需要简单的法则</div>
    </div>
    <div class="hud br">Signals <b ref="sigRef">0000</b></div>

    <div ref="cardRef" id="card">
      <div class="inner">
        <div class="k"><i class="dot"></i><span ref="cKRef">NODE</span></div>
        <h2 ref="cTRef">Echoes</h2>
        <p ref="cSRef"></p>
        <div class="bar"><b ref="cBRef"></b></div>
        <div class="row"><span>Resonance</span><em ref="cRRef"></em></div>
        <div class="row"><span>Frequency</span><em ref="cFRef"></em></div>
        <div class="row"><span>Linked</span><em ref="cLRef"></em></div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps<{
  cardHovered?: boolean
}>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
const grainRef = ref<HTMLDivElement | null>(null)
const sigRef = ref<HTMLElement | null>(null)
const cardRef = ref<HTMLDivElement | null>(null)
const cKRef = ref<HTMLElement | null>(null)
const cTRef = ref<HTMLElement | null>(null)
const cSRef = ref<HTMLElement | null>(null)
const cBRef = ref<HTMLElement | null>(null)
const cRRef = ref<HTMLElement | null>(null)
const cFRef = ref<HTMLElement | null>(null)
const cLRef = ref<HTMLElement | null>(null)

const cursorHidden = ref(false)
let isCardHovered = Boolean(props.cardHovered)

watch(
  () => props.cardHovered,
  (val) => {
    isCardHovered = Boolean(val)
    if (isCardHovered) {
      cursorHidden.value = false
    }
  },
)

let cleanupFn: (() => void) | null = null

onMounted(() => {
  const cv = canvasRef.value
  const grainEl = grainRef.value
  const sigEl = sigRef.value
  const card = cardRef.value
  const cK = cKRef.value
  const cT = cTRef.value
  const cS = cSRef.value
  const cB = cBRef.value
  const cR = cRRef.value
  const cF = cFRef.value
  const cL = cLRef.value
  if (!cv || !grainEl || !sigEl || !card || !cK || !cT || !cS || !cB || !cR || !cF || !cL) return

  const dctx = cv.getContext('2d')!
  const sc = document.createElement('canvas')
  const sctx = sc.getContext('2d')!
  const b1 = document.createElement('canvas')
  const b1x = b1.getContext('2d')!
  const b2 = document.createElement('canvas')
  const b2x = b2.getContext('2d')!

  const TAU = Math.PI * 2
  const clamp = (v: number, a: number, b: number) => Math.min(b, Math.max(a, v))
  const lerp = (a: number, b: number, t: number) => a + (b - a) * t
  const rnd = (a = 1, b?: number) => (b === undefined ? Math.random() * a : a + Math.random() * (b - a))
  const ease = (t: number) => 1 - Math.pow(1 - t, 3)
  const gauss = () => (Math.random() + Math.random() + Math.random() - 1.5) * 2

  b1x.imageSmoothingQuality = 'high'
  b2x.imageSmoothingQuality = 'high'
  dctx.imageSmoothingQuality = 'high'

  let W = 0
  let H = 0
  let DPR = 1
  let bgGrad: CanvasGradient | null = null

  /* ---------- film grain (1:1 original) ---------- */
  {
    const g = document.createElement('canvas')
    g.width = g.height = 200
    const x = g.getContext('2d')!
    const id = x.createImageData(200, 200)
    for (let i = 0; i < 40000; i++) {
      const v = Math.random() * 255
      id.data[i * 4] = v
      id.data[i * 4 + 1] = v
      id.data[i * 4 + 2] = v * 1.05
      id.data[i * 4 + 3] = 255
    }
    x.putImageData(id, 0, 0)
    grainEl.style.backgroundImage = `url(${g.toDataURL()})`
  }

  /* ---------- value noise & flow field (1:1 original) ---------- */
  const P = new Uint8Array(512)
  {
    const a = Array.from({ length: 256 }, (_, idx) => idx)
    for (let i = 255; i > 0; i--) {
      const j = (Math.random() * (i + 1)) | 0
      ;[a[i], a[j]] = [a[j], a[i]]
    }
    for (let i = 0; i < 512; i++) P[i] = a[i & 255]
  }
  const gn = (x: number, y: number) => P[P[x & 255] + (y & 255)] / 255
  function noise(x: number, y: number): number {
    const xi = Math.floor(x)
    const yi = Math.floor(y)
    const xf = x - xi
    const yf = y - yi
    const u = xf * xf * (3 - 2 * xf)
    const v = yf * yf * (3 - 2 * yf)
    return lerp(
      lerp(gn(xi, yi), gn(xi + 1, yi), u),
      lerp(gn(xi, yi + 1), gn(xi + 1, yi + 1), u),
      v,
    )
  }
  const flowAngle = (x: number, y: number, t: number) =>
    (noise(x * 0.0021 + t * 0.03, y * 0.0021 - t * 0.025) * 2 +
      noise(x * 0.006 - t * 0.05, y * 0.006 + 7.3) * 0.7) *
    TAU *
    0.8

  /* ---------- palette & sprites (1:1 original) ---------- */
  const PAL: [number, number, number][] = [
    [88, 240, 255],
    [156, 112, 255],
    [255, 104, 196],
    [255, 216, 160],
  ]
  const PNAME = ['Bioluminescent', 'Nebula', 'Rose', 'Amber']
  const rgba = (c: [number, number, number], a: number) =>
    `rgba(${c[0]},${c[1]},${c[2]},${Math.max(0, a).toFixed(3)})`

  function makeSprite(c: [number, number, number]): HTMLCanvasElement {
    const s = document.createElement('canvas')
    s.width = s.height = 128
    const x = s.getContext('2d')!
    const g = x.createRadialGradient(64, 64, 0, 64, 64, 64)
    const w = c.map((v) => Math.round(lerp(v, 255, 0.65)))
    g.addColorStop(0, 'rgba(255,255,255,1)')
    g.addColorStop(0.07, `rgba(${w.join(',')},.95)`)
    g.addColorStop(0.2, rgba(c, 0.5))
    g.addColorStop(0.45, rgba(c, 0.15))
    g.addColorStop(0.75, rgba(c, 0.04))
    g.addColorStop(1, rgba(c, 0))
    x.fillStyle = g
    x.fillRect(0, 0, 128, 128)
    return s
  }
  const SPR = PAL.map(makeSprite)
  function spr(i: number, x: number, y: number, size: number, a: number) {
    if (a <= 0.004 || size <= 0.01) return
    sctx.globalAlpha = Math.min(1, a)
    sctx.drawImage(SPR[i], x - size / 2, y - size / 2, size, size)
  }

  /* ---------- poetic data (1:1 original) ---------- */
  const WORDS: [string, string][] = [
    ['Echoes', '回声 · 沉入水底的低语'],
    ['Synapse', '突触 · 光在两端之间犹豫'],
    ['Aurora', '极光 · 夜的另一种呼吸'],
    ['Void', '虚空 · 万物未曾命名之处'],
    ['Lumen', '流明 · 微小而固执的光'],
    ['Drift', '漂流 · 随潮汐而不语'],
    ['Halcyon', '静谧 · 风暴之眼的安宁'],
    ['Nebula', '星云 · 尘埃里的记忆'],
    ['Solace', '慰藉 · 暗处的一盏灯'],
    ['Tidal', '潮汐 · 月亮留下的指纹'],
    ['Ember', '余烬 · 冷却中的心跳'],
    ['Mirage', '幻影 · 看见而不可触'],
    ['Quiver', '轻颤 · 触须记得风'],
    ['Oblivion', '遗忘 · 温柔的橡皮'],
    ['Reverie', '遐想 · 睁着眼的梦'],
    ['Zenith', '天顶 · 光抵达的终点'],
    ['Cipher', '密语 · 只对星星开口'],
    ['Vesper', '暮星 · 夜幕的第一声叹息'],
    ['Abyss', '深渊 · 向下生长的光'],
    ['Bloom', '绽放 · 缓慢的爆炸'],
    ['Murmur', '呢喃 · 神经末梢的絮语'],
    ['Pulse', '脉动 · 宇宙的节拍器'],
    ['Eclipse', '蚀 · 彼此遮蔽的温柔'],
    ['Fathom', '测深 · 丈量未知的长度'],
    ['Lull', '止息 · 潮落之前的片刻'],
    ['Prism', '棱镜 · 把光拆成情绪'],
    ['Orbit', '轨道 · 被引力温柔束缚'],
    ['Silt', '淤泥 · 时间沉淀的星屑'],
    ['Glimmer', '微光 · 将熄未熄'],
    ['Nocturne', '夜曲 · 无声的旋律'],
    ['Mycelia', '菌丝 · 大地底下的网络'],
    ['Cinder', '灰烬 · 曾经是火焰的形状'],
    ['Halo', '光环 · 靠近时才显形'],
    ['Wisp', '游丝 · 一缕不肯散去的念'],
    ['Lethe', '忘川 · 流向彼岸的静水'],
    ['Tessera', '镶嵌 · 碎片拼成的黎明'],
  ]

  interface Tendril {
    n: number
    seg: number
    ox: number
    off: number
    sp: number
    x: number[]
    y: number[]
    px: number[]
    py: number[]
  }

  interface NodeObj {
    i: number
    nx: number
    ny: number
    x: number
    y: number
    vx: number
    vy: number
    r: number
    c: number
    depth: number
    ph: number
    name: string
    sub: string
    res: number
    freq: number
    glow: number
    f: number
    hv: number
    refr: number
    b: number
    adj: EdgeObj[]
    nb: NodeObj[]
    tend: Tendril[]
  }

  interface PulseObj {
    t: number
    dir: number
    sp: number
    power: number
  }

  interface EdgeObj {
    a: NodeObj
    b: NodeObj
    key: string
    cur: number
    want: boolean
    vis: number
    seed: number
    curve: number
    pulses: PulseObj[]
    en: number
    len: number
    mx: number
    my: number
  }

  interface StarObj {
    x: number
    y: number
    z: number
    tw: number
    ph: number
    sz: number
    mote: boolean
    c: number
  }

  interface SparkObj {
    x: number
    y: number
    vx: number
    vy: number
    l: number
    m: number
    sz: number
    c: number
  }

  interface RippleObj {
    x: number
    y: number
    r: number
    max: number
    v: number
    shock: boolean
    c: number
    c2?: number
  }

  interface TrailObj {
    x: number
    y: number
    t: number
  }

  /* ---------- state ---------- */
  let nodes: NodeObj[] = []
  let edges: EdgeObj[] = []
  let stars: StarObj[] = []
  let sparks: SparkObj[] = []
  let ripples: RippleObj[] = []
  const trail: TrailObj[] = []
  const emap = new Map<string, EdgeObj>()

  let T = 0
  let sig = 0
  let hov: NodeObj | null = null
  let relinkTick = 0
  let mx = -999
  let my = -999
  let sx = -999
  let sy = -999
  let msp = 0
  let active = false
  let travel = 0
  let pmx = 0
  let pmy = 0
  let ringR = 10
  let touchTimer: number | null = null
  let cardX = 0
  let cardY = 0
  let cardShown = false
  let cw = 240
  let ch = 200
  let cardRight = true
  let lastHovFire = 0

  /* ---------- build world (1:1 original) ---------- */
  function resize() {
    DPR = Math.min(window.devicePixelRatio || 1, 1.5)
    W = window.innerWidth
    H = window.innerHeight
    for (const c of [cv!, sc]) {
      c.width = Math.round(W * DPR)
      c.height = Math.round(H * DPR)
    }
    b1.width = Math.max(1, Math.ceil(W / 4))
    b1.height = Math.max(1, Math.ceil(H / 4))
    b2.width = Math.max(1, Math.ceil(W / 14))
    b2.height = Math.max(1, Math.ceil(H / 14))
    dctx.setTransform(DPR, 0, 0, DPR, 0, 0)
    bgGrad = dctx.createRadialGradient(W * 0.5, H * 0.42, 0, W * 0.5, H * 0.5, Math.max(W, H) * 0.78)
    bgGrad.addColorStop(0, '#0c1230')
    bgGrad.addColorStop(0.45, '#080a1e')
    bgGrad.addColorStop(1, '#03030a')
  }

  function build() {
    const N = clamp(Math.round((W * H) / 32000), 20, 36)
    const centers = Array.from({ length: 5 }, () => [rnd(0.2, 0.8), rnd(0.24, 0.76)])
    const minD = Math.sqrt((W * H) / N) * 0.55
    const pts: [number, number][] = []
    for (let i = 0; i < N; i++) {
      let best: [number, number] = [0.5, 0.5]
      for (let t = 0; t < 50; t++) {
        let nx: number
        let ny: number
        if (Math.random() < 0.72) {
          const c = centers[(Math.random() * 5) | 0]
          nx = c[0] + gauss() * 0.15
          ny = c[1] + gauss() * 0.15
        } else {
          nx = rnd(0.06, 0.94)
          ny = rnd(0.08, 0.92)
        }
        nx = clamp(nx, 0.05, 0.95)
        ny = clamp(ny, 0.08, 0.92)
        best = [nx, ny]
        if (pts.every((p) => Math.hypot((p[0] - nx) * W, (p[1] - ny) * H) > minD)) break
      }
      pts.push(best)
    }

    const words = WORDS.slice().sort(() => Math.random() - 0.5)
    nodes = pts.map((p, i) => {
      const r = 2.6 + Math.pow(Math.random(), 2.3) * 7.4
      const rr = Math.random()
      const c = rr < 0.38 ? 0 : rr < 0.7 ? 1 : rr < 0.91 ? 2 : 3
      const w = words[i % words.length]
      const n: NodeObj = {
        i,
        nx: p[0],
        ny: p[1],
        x: W / 2 + rnd(-24, 24),
        y: H / 2 + rnd(-24, 24),
        vx: (p[0] - 0.5) * rnd(2, 6),
        vy: (p[1] - 0.5) * rnd(2, 6),
        r,
        c,
        depth: rnd(0.35, 1),
        ph: rnd(TAU),
        name: w[0],
        sub: w[1],
        res: rnd(0.38, 0.97),
        freq: rnd(120, 960),
        glow: 0,
        f: 1,
        hv: 0,
        refr: 0,
        b: 0,
        adj: [],
        nb: [],
        tend: [],
      }
      const tc = r > 3.8 ? 2 + Math.floor(r / 2.2) : Math.random() < 0.3 ? 1 : 0
      for (let k = 0; k < tc; k++) {
        const len = 7 + Math.floor(r * 1.1 + rnd(0, 4))
        const seg = 3.6 + r * 0.7 + rnd(0, 2)
        const td: Tendril = {
          n: len,
          seg,
          ox: lerp(-1, 1, (k + 0.5) / tc) + rnd(-0.1, 0.1),
          off: rnd(len),
          sp: rnd(0, 2),
          x: [],
          y: [],
          px: [],
          py: [],
        }
        for (let j = 0; j < len; j++) {
          td.x.push(n.x)
          td.y.push(n.y + j * seg)
          td.px.push(n.x)
          td.py.push(n.y + j * seg)
        }
        n.tend.push(td)
      }
      return n
    })

    edges = []
    emap.clear()
    sparks = []
    ripples = []
    hov = null
    relink()

    stars = []
    for (let i = 0; i < 300; i++) {
      const mote = i < 36
      stars.push({
        x: Math.random(),
        y: Math.random(),
        z: rnd(0.15, 1),
        tw: rnd(0.4, 2),
        ph: rnd(TAU),
        sz: mote ? rnd(14, 34) : Math.random() < 0.12 ? 1.8 : 1,
        mote,
        c: (Math.random() * 3) | 0,
      })
    }
  }

  /* ---------- graph (1:1 original) ---------- */
  function link(a: NodeObj, b: NodeObj) {
    const key = a.i < b.i ? `${a.i}_${b.i}` : `${b.i}_${a.i}`
    let e = emap.get(key)
    if (!e) {
      e = {
        a,
        b,
        key,
        cur: 0,
        want: true,
        vis: 1,
        seed: rnd(TAU),
        curve: rnd(-0.25, 0.25),
        pulses: [],
        en: 0,
        len: 1,
        mx: 0,
        my: 0,
      }
      emap.set(key, e)
      edges.push(e)
    }
    e.want = true
  }

  function relink() {
    const Lmax = Math.sqrt((W * H) / nodes.length) * 1.55
    edges.forEach((e) => {
      e.want = false
    })
    nodes.forEach((n) => {
      n.adj = []
      n.nb = []
    })
    for (const n of nodes) {
      const ds = nodes
        .filter((m) => m !== n)
        .map((m) => [m, Math.hypot(m.x - n.x, m.y - n.y)] as const)
        .sort((a, b) => a[1] - b[1])
      let c = 0
      for (const [m, d] of ds) {
        if (c >= 3 || d > Lmax) break
        link(n, m)
        c++
      }
    }
    edges = edges.filter((e) => {
      if (e.want || e.cur > 0.01) return true
      emap.delete(e.key)
      return false
    })
    for (const e of edges) {
      if (e.want) {
        e.a.adj.push(e)
        e.b.adj.push(e)
        e.a.nb.push(e.b)
        e.b.nb.push(e.a)
      }
    }
  }

  /* ---------- signals (1:1 original) ---------- */
  function spawnPulse(e: EdgeObj, from: NodeObj, pw: number) {
    e.pulses.push({ t: from === e.a ? 0 : 1, dir: from === e.a ? 1 : -1, sp: rnd(3, 5), power: pw })
  }

  function fire(n: NodeObj, pw: number, from?: EdgeObj) {
    if (T < n.refr) return
    n.refr = T + 0.7
    n.glow = Math.min(1.6, n.glow + pw)
    sig++
    ripples.push({ x: n.x, y: n.y, r: n.r * 2, max: 50 + n.r * 8, v: 1.2, shock: false, c: n.c })
    if (pw < 0.22) return
    for (const e of n.adj) {
      if (e === from) continue
      if (Math.random() < 0.8) spawnPulse(e, n, pw * 0.78)
    }
  }

  function addSpark(x: number, y: number, vx: number, vy: number, c?: number, sz?: number, m?: number) {
    if (sparks.length > 650) sparks.shift()
    sparks.push({
      x,
      y,
      vx,
      vy,
      l: 0,
      m: m || rnd(40, 90),
      sz: sz || rnd(1.2, 3.2),
      c: c === undefined ? (Math.random() * 3) | 0 : c,
    })
  }

  /* ---------- input ---------- */
  function onMove(e: PointerEvent) {
    const x = e.clientX
    const y = e.clientY
    if (!active) {
      sx = mx = x
      sy = my = y
    }
    const dx = x - mx
    const dy = y - my
    mx = x
    my = y
    active = true
    cursorHidden.value = !isCardHovered

    const sp = Math.hypot(dx, dy)
    msp = Math.max(msp, sp)
    travel += sp

    if (!isCardHovered) {
      const cnt = Math.min(6, Math.floor(sp / 5))
      for (let i = 0; i < cnt; i++) {
        const a = rnd(TAU)
        const s = rnd(0.2, 1.4)
        addSpark(x + rnd(-6, 6), y + rnd(-6, 6), dx * 0.06 + Math.cos(a) * s, dy * 0.06 + Math.sin(a) * s)
      }
      if (travel > 110) {
        travel = 0
        ripples.push({ x, y, r: 4, max: 70, v: 0.9, shock: false, c: (Math.random() * 3) | 0 })
      }
    }
    if (e.pointerType === 'touch') {
      if (touchTimer) window.clearTimeout(touchTimer)
      touchTimer = window.setTimeout(() => {
        active = false
        cursorHidden.value = false
      }, 2600)
    }
  }

  function onDown(e: PointerEvent) {
    if (isCardHovered) return
    onMove(e)
    ripples.push({
      x: e.clientX,
      y: e.clientY,
      r: 6,
      max: Math.max(W, H) * 0.55,
      v: 10,
      shock: true,
      c: 0,
      c2: 1,
    })
    for (let i = 0; i < 46; i++) {
      const a = rnd(TAU)
      const s = rnd(1, 5.5)
      addSpark(e.clientX, e.clientY, Math.cos(a) * s, Math.sin(a) * s, undefined, rnd(1.4, 3.6), rnd(50, 110))
    }
  }

  function onLeave(e: PointerEvent) {
    if (e.pointerType !== 'touch') {
      active = false
      cursorHidden.value = false
    }
  }

  let rzT: number | undefined
  function onResize() {
    window.clearTimeout(rzT)
    rzT = window.setTimeout(() => {
      resize()
      build()
      T = 0
    }, 200)
  }

  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerdown', onDown)
  window.addEventListener('pointerleave', onLeave)
  window.addEventListener('resize', onResize)

  /* ---------- card (1:1 original) ---------- */
  function setCard(n: NodeObj) {
    cK!.textContent = 'NODE ' + String(n.i + 1).padStart(2, '0') + ' · ' + PNAME[n.c]
    cT!.textContent = n.name
    cS!.textContent = n.sub
    cL!.textContent =
      n.nb
        .slice(0, 3)
        .map((m) => m.name)
        .join(' · ') || '—'
    card!.style.setProperty('--c', PAL[n.c].join(','))
    const inner = card!.firstElementChild as HTMLElement | null
    if (inner) {
      inner.style.transition = 'none'
      inner.style.transform = 'translateY(8px) scale(.975)'
      void inner.offsetWidth
      inner.style.transition = ''
      inner.style.transform = ''
    }
    ch = card!.offsetHeight
    cw = card!.offsetWidth
  }

  function updateCard() {
    if (hov && !isCardHovered) {
      const n = hov
      cardRight = n.x + n.r * 1.5 + 40 + cw < W - 12
      const tx = cardRight ? n.x + n.r * 1.5 + 36 : n.x - n.r * 1.5 - 36 - cw
      const ty = clamp(n.y - 30, 12, H - ch - 12)
      if (!cardShown) {
        cardX = tx
        cardY = ty
        cardShown = true
        card!.classList.add('show')
      }
      cardX += (tx - cardX) * 0.16
      cardY += (ty - cardY) * 0.16
      card!.style.transform = `translate3d(${cardX.toFixed(1)}px,${cardY.toFixed(1)}px,0)`
      const res = clamp(n.res + n.glow * 0.08, 0, 0.99)
      cR!.textContent = (res * 100).toFixed(0) + '%'
      cB!.style.width = (res * 100).toFixed(1) + '%'
      cF!.textContent = (n.freq + Math.sin(T * 2 + n.ph) * 0.6).toFixed(1) + ' Hz'
    } else if (cardShown) {
      cardShown = false
      card!.classList.remove('show')
    }
  }

  /* ---------- simulation (fixed 60Hz, 1:1 original) ---------- */
  function step() {
    T += 1 / 60
    sx += (mx - sx) * 0.22
    sy += (my - sy) * 0.22
    msp *= 0.9
    const tpx = active ? sx / W - 0.5 : 0
    const tpy = active ? sy / H - 0.5 : 0
    pmx += (tpx - pmx) * 0.03
    pmy += (tpy - pmy) * 0.03

    // trail
    if (active && !isCardHovered) trail.push({ x: sx, y: sy, t: T })
    while (trail.length && T - trail[0].t > 0.9) trail.shift()

    // hover detect (paused while hovering centered login card)
    let best: NodeObj | null = null
    let bd = 1e9
    if (active && !isCardHovered) {
      for (const n of nodes) {
        const d = Math.hypot(n.x - mx, n.y - my) - Math.max(22, n.r * 2.6 + 10) - (n === hov ? 12 : 0)
        if (d < 0 && d < bd) {
          bd = d
          best = n
        }
      }
    }
    if (best !== hov) {
      hov = best
      if (hov) {
        fire(hov, 1)
        lastHovFire = T
        setCard(hov)
      }
    } else if (hov && T - lastHovFire > 0.9) {
      fire(hov, 0.55)
      lastHovFire = T
    }

    // spontaneous neural firing
    if (Math.random() < 1 / 85 && nodes.length) {
      fire(nodes[(Math.random() * nodes.length) | 0], 1)
    }

    // ripples
    for (let k = ripples.length - 1; k >= 0; k--) {
      const rp = ripples[k]
      rp.r += rp.v
      rp.v *= rp.shock ? 0.985 : 0.975
      if (rp.shock) {
        for (const n of nodes) {
          const dx = n.x - rp.x
          const dy = n.y - rp.y
          const d = Math.hypot(dx, dy) + 0.01
          const off = Math.abs(d - rp.r)
          if (off < 60) {
            const imp = 2.4 * (1 - rp.r / rp.max) * (1 - off / 60)
            n.vx += (dx / d) * imp
            n.vy += (dy / d) * imp
            if (off < 28) fire(n, 0.7)
          }
        }
      }
      if (rp.r > rp.max || rp.v < 0.12) ripples.splice(k, 1)
    }

    // nodes
    const R = 230
    for (const n of nodes) {
      const hx = n.nx * W + pmx * n.depth * -50
      const hy = n.ny * H + pmy * n.depth * -40
      let ax = (hx - n.x) * 0.0022
      let ay = (hy - n.y) * 0.0022
      const a = flowAngle(n.x, n.y, T + n.ph)
      ax += Math.cos(a) * 0.04
      ay += Math.sin(a) * 0.04
      if (active) {
        const dx = n.x - mx
        const dy = n.y - my
        const d = Math.hypot(dx, dy) + 0.001
        if (d < R) {
          const u = 1 - d / R
          const rep = Math.max(0, 1 - d / 120)
          const att = u * (1 - rep)
          const fr = rep * 0.38 - att * 0.06
          const sp = Math.min(1, msp / 22)
          ax += (dx / d) * fr - (dy / d) * u * 0.09 * sp
          ay += (dy / d) * fr + (dx / d) * u * 0.09 * sp
          n.glow += u * u * 0.012
        }
      }
      n.vx = (n.vx + ax) * 0.93
      n.vy = (n.vy + ay) * 0.93
      n.x += n.vx
      n.y += n.vy
      n.glow = Math.min(1.6, n.glow) * 0.983
      n.b = Math.sin(T * 1.1 - (n.nx * 3 + n.ny * 2) + n.ph * 0.2)

      // focus
      const tf = !hov ? 1 : n === hov ? 1 : hov.nb.includes(n) ? 0.7 : 0.13
      n.f += (tf - n.f) * 0.1
      n.hv += ((n === hov ? 1 : 0) - n.hv) * 0.12

      // Verlet tendrils
      for (const td of n.tend) {
        const rx = n.x + td.ox * n.r * 0.7
        const ry = n.y + n.r * 0.35
        td.x[0] = rx
        td.y[0] = ry
        const g = 0.05 + 0.045 * Math.sin(T * 1.1 + n.ph)
        for (let j = 1; j < td.n; j++) {
          let vx = (td.x[j] - td.px[j]) * 0.955
          let vy = (td.y[j] - td.py[j]) * 0.955
          const k = j / td.n
          const fa = flowAngle(td.x[j] * 0.8, td.y[j] * 0.8, T * 1.5)
          vx += Math.cos(fa) * 0.05 * k + td.ox * 0.03 * (1 - k)
          vy += Math.sin(fa) * 0.04 * k + g * (0.4 + k)
          if (active) {
            const dx = td.x[j] - mx
            const dy = td.y[j] - my
            const d = Math.hypot(dx, dy) + 0.01
            if (d < 120) {
              const u = 1 - d / 120
              vx += (dx / d) * u * 1.1
              vy += (dy / d) * u * 1.1
            }
          }
          td.px[j] = td.x[j]
          td.py[j] = td.y[j]
          td.x[j] += vx
          td.y[j] += vy
        }
        for (let j = 1; j < td.n; j++) {
          const dx = td.x[j] - td.x[j - 1]
          const dy = td.y[j] - td.y[j - 1]
          const d = Math.hypot(dx, dy) || 1
          td.x[j] = td.x[j - 1] + (dx / d) * td.seg
          td.y[j] = td.y[j - 1] + (dy / d) * td.seg
        }
      }
    }

    if (++relinkTick % 24 === 0) relink()

    // edges & pulses
    for (const e of edges) {
      e.cur += ((e.want ? 1 : 0) - e.cur) * 0.05
      e.len = Math.hypot(e.b.x - e.a.x, e.b.y - e.a.y) + 1
      const tv = !hov ? 1 : e.a === hov || e.b === hov ? 1.7 : 0.1
      e.vis += (tv - e.vis) * 0.08
      e.en *= 0.95
      for (let k = e.pulses.length - 1; k >= 0; k--) {
        const p = e.pulses[k]
        p.t += (p.dir * p.sp) / e.len
        e.en = Math.max(e.en, p.power)
        if (p.t >= 1 || p.t <= 0) {
          const target = p.dir > 0 ? e.b : e.a
          e.pulses.splice(k, 1)
          fire(target, p.power, e)
          target.glow = Math.min(1.6, target.glow + p.power * 0.5)
        }
      }
    }

    // sparks
    for (let k = sparks.length - 1; k >= 0; k--) {
      const s = sparks[k]
      const a = flowAngle(s.x, s.y, T)
      s.vx += Math.cos(a) * 0.04
      s.vy += Math.sin(a) * 0.04 - 0.004
      s.vx *= 0.975
      s.vy *= 0.975
      s.x += s.vx
      s.y += s.vy
      if (++s.l > s.m) sparks.splice(k, 1)
    }

    // spores from hovered node
    if (hov && Math.random() < 0.35) {
      const a = rnd(TAU)
      addSpark(
        hov.x + Math.cos(a) * hov.r * 1.5,
        hov.y + Math.sin(a) * hov.r * 1.5,
        Math.cos(a) * 0.5,
        Math.sin(a) * 0.5 - 0.2,
        hov.c,
        rnd(1, 2.4),
        rnd(60, 120),
      )
    }
  }

  /* ---------- render (1:1 original + safe arc clamping) ---------- */
  const qpt = (a: NodeObj, cx: number, cy: number, b: NodeObj, t: number, k: number) => {
    const u = 1 - t
    return k === 0
      ? u * u * a.x + 2 * u * t * cx + t * t * b.x
      : u * u * a.y + 2 * u * t * cy + t * t * b.y
  }
  const NEB = [
    { c: 0, x: 0.22, y: 0.3, r: 0.55, a: 0.075, sp: 0.07 },
    { c: 1, x: 0.78, y: 0.62, r: 0.6, a: 0.09, sp: 0.05 },
    { c: 2, x: 0.5, y: 0.85, r: 0.5, a: 0.04, sp: 0.08 },
    { c: 1, x: 0.4, y: 0.15, r: 0.45, a: 0.05, sp: 0.06 },
  ]
  let sigShown = -1

  function render() {
    const breath = 0.5 + 0.5 * Math.sin(T * 0.9)
    const ap = ease(clamp((T - 0.3) / 3, 0, 1))
    const ap2 = ease(clamp((T - 1) / 2.5, 0, 1))

    /* --- background --- */
    dctx.setTransform(DPR, 0, 0, DPR, 0, 0)
    dctx.globalCompositeOperation = 'source-over'
    dctx.globalAlpha = 1
    if (bgGrad) {
      dctx.fillStyle = bgGrad
      dctx.fillRect(0, 0, W, H)
    }
    dctx.globalCompositeOperation = 'lighter'
    const mxd = Math.max(W, H)
    NEB.forEach((nb, i) => {
      const cx = (nb.x + 0.06 * Math.sin(T * nb.sp + i * 2)) * W - pmx * 30 * (i + 1) * 0.4
      const cy = (nb.y + 0.05 * Math.cos(T * nb.sp * 1.3 + i)) * H - pmy * 24
      const g = dctx.createRadialGradient(cx, cy, 0, cx, cy, Math.max(1, nb.r * mxd))
      const a = nb.a * (0.75 + 0.25 * breath) * ap
      g.addColorStop(0, rgba(PAL[nb.c], a))
      g.addColorStop(1, rgba(PAL[nb.c], 0))
      dctx.fillStyle = g
      dctx.fillRect(0, 0, W, H)
    })
    for (const s of stars) {
      const x = ((s.x + T * 0.0006 * s.z) % 1) * W - pmx * 36 * s.z
      const y = ((s.y - T * 0.0003 * s.z + 1) % 1) * H - pmy * 28 * s.z
      const tw = 0.5 + 0.5 * Math.sin(T * s.tw + s.ph)
      if (s.mote) {
        dctx.globalAlpha = 0.05 * (0.4 + tw) * ap * (hov ? 0.5 : 1)
        dctx.drawImage(SPR[s.c], x - s.sz / 2, y - s.sz / 2, s.sz, s.sz)
      } else {
        dctx.globalAlpha = (0.12 + 0.55 * tw) * s.z * ap
        dctx.fillStyle = s.c === 1 ? '#c9b8ff' : s.c === 2 ? '#bff6ff' : '#e6eeff'
        dctx.fillRect(x, y, s.sz, s.sz)
      }
    }
    dctx.globalAlpha = 1

    /* --- scene layer --- */
    sctx.setTransform(DPR, 0, 0, DPR, 0, 0)
    sctx.globalCompositeOperation = 'source-over'
    sctx.globalAlpha = 1
    sctx.clearRect(0, 0, W, H)
    sctx.globalCompositeOperation = 'lighter'
    sctx.lineCap = 'round'
    sctx.lineJoin = 'round'

    // mouse trail ribbon
    if (trail.length > 2) {
      for (let i = 1; i < trail.length; i++) {
        const p = trail[i - 1]
        const q = trail[i]
        const age = clamp((T - q.t) / 0.9, 0, 1)
        const al = Math.pow(1 - age, 2)
        const c = PAL[0]
        const d = PAL[1]
        const m = (Math.sin(q.t * 2) + 1) / 2
        const col: [number, number, number] = [lerp(c[0], d[0], m), lerp(c[1], d[1], m), lerp(c[2], d[2], m)]
        sctx.strokeStyle = rgba(col, al * 0.55)
        sctx.lineWidth = 1 + al * 4
        sctx.beginPath()
        sctx.moveTo(p.x, p.y)
        sctx.lineTo(q.x, q.y)
        sctx.stroke()
      }
    }

    // edges (dual-curve filaments + cursor bend + pulse trails)
    for (const e of edges) {
      const a = e.a
      const b = e.b
      const vis = e.cur * e.vis * ap2
      if (vis < 0.01) continue
      const dx = b.x - a.x
      const dy = b.y - a.y
      const len = e.len
      const nx = -dy / len
      const ny = dx / len
      const mxp = (a.x + b.x) / 2
      const myp = (a.y + b.y) / 2
      let pushx = 0
      let pushy = 0
      if (active) {
        const ddx = mxp - sx
        const ddy = myp - sy
        const dd = Math.hypot(ddx, ddy) + 0.01
        if (dd < 190) {
          const u = 1 - dd / 190
          pushx = (ddx / dd) * u * 46
          pushy = (ddy / dd) * u * 46
        }
      }
      e.mx += (pushx - e.mx) * 0.12
      e.my += (pushy - e.my) * 0.12
      const b1c = (e.curve + 0.18 * Math.sin(T * 0.7 + e.seed)) * len
      const b2c = (-e.curve * 0.7 + 0.16 * Math.sin(T * 0.9 + e.seed * 2)) * len
      const c1x = mxp + nx * b1c + e.mx
      const c1y = myp + ny * b1c + e.my
      const c2x = mxp + nx * b2c + e.mx
      const c2y = myp + ny * b2c + e.my
      const f = (a.f + b.f) / 2
      const al = vis * (0.17 + 0.32 * f) * (1 + e.en * 1.1)
      const ca = PAL[a.c]
      const cb = PAL[b.c]
      const g = sctx.createLinearGradient(a.x, a.y, b.x, b.y)
      g.addColorStop(0, rgba(ca, al))
      g.addColorStop(1, rgba(cb, al))
      sctx.strokeStyle = g
      sctx.lineWidth = 0.8 + f * 0.5
      sctx.beginPath()
      sctx.moveTo(a.x, a.y)
      sctx.quadraticCurveTo(c1x, c1y, b.x, b.y)
      sctx.stroke()

      sctx.lineWidth = 0.5
      sctx.globalAlpha = 0.55
      sctx.beginPath()
      sctx.moveTo(a.x, a.y)
      sctx.quadraticCurveTo(c2x, c2y, b.x, b.y)
      sctx.stroke()
      sctx.globalAlpha = 1

      if (e.en > 0.06) {
        const g2 = sctx.createLinearGradient(a.x, a.y, b.x, b.y)
        g2.addColorStop(0, rgba(ca, e.en * 0.35 * Math.min(vis, 1)))
        g2.addColorStop(1, rgba(cb, e.en * 0.35 * Math.min(vis, 1)))
        sctx.strokeStyle = g2
        sctx.lineWidth = 1.8
        sctx.beginPath()
        sctx.moveTo(a.x, a.y)
        sctx.quadraticCurveTo(c1x, c1y, b.x, b.y)
        sctx.stroke()
      }

      // data pulses
      const pv = Math.min(vis, 1.1)
      for (const p of e.pulses) {
        const col = p.dir > 0 ? ca : cb
        const ci = p.dir > 0 ? a.c : b.c
        for (let k = 0; k < 9; k++) {
          const t0 = clamp(p.t - p.dir * k * 0.02, 0, 1)
          const t1 = clamp(p.t - p.dir * (k + 1) * 0.02, 0, 1)
          const al2 = Math.pow(1 - k / 9, 1.6) * (0.45 + p.power * 0.5) * pv
          sctx.strokeStyle = rgba(col, al2)
          sctx.lineWidth = 2.4 * (1 - k / 10)
          sctx.beginPath()
          sctx.moveTo(qpt(a, c1x, c1y, b, t0, 0), qpt(a, c1x, c1y, b, t0, 1))
          sctx.lineTo(qpt(a, c1x, c1y, b, t1, 0), qpt(a, c1x, c1y, b, t1, 1))
          sctx.stroke()
        }
        const hx = qpt(a, c1x, c1y, b, clamp(p.t, 0, 1), 0)
        const hy = qpt(a, c1x, c1y, b, clamp(p.t, 0, 1), 1)
        spr(ci, hx, hy, 11 + p.power * 14, pv * 0.95)
      }
    }
    sctx.globalAlpha = 1

    // tendrils
    for (const n of nodes) {
      const foc = (0.2 + 0.8 * n.f) * ap2 * (0.7 + n.glow * 0.5)
      if (foc < 0.01) continue
      const col = PAL[n.c]
      for (const td of n.tend) {
        for (let j = 1; j < td.n; j++) {
          const k = j / (td.n - 1)
          const al = Math.pow(1 - k, 1.4) * 0.5 * foc
          if (al < 0.012) continue
          sctx.strokeStyle = rgba(col, al)
          sctx.lineWidth = Math.max(0.4, (1 - k) * n.r * 0.2 + 0.35)
          sctx.beginPath()
          sctx.moveTo(td.x[j - 1], td.y[j - 1])
          sctx.lineTo(td.x[j], td.y[j])
          sctx.stroke()
        }
        const bj = Math.floor((T * (4 + td.sp) + td.off) % td.n)
        spr(n.c, td.x[bj], td.y[bj], 6 + n.r * 0.3, 0.75 * (1 - bj / td.n) * foc)
        spr(n.c, td.x[td.n - 1], td.y[td.n - 1], 5, 0.5 * foc)
      }
    }
    sctx.globalAlpha = 1

    // ripples
    for (const rp of ripples) {
      const u = clamp(rp.r / rp.max, 0, 1)
      const al = Math.pow(1 - u, 2)
      const col = PAL[rp.c]
      sctx.strokeStyle = rgba(col, al * (rp.shock ? 0.55 : 0.5))
      sctx.lineWidth = 1 + (1 - u) * (rp.shock ? 3 : 1.6)
      sctx.beginPath()
      sctx.arc(rp.x, rp.y, Math.max(0.01, rp.r), 0, TAU)
      sctx.stroke()
      sctx.strokeStyle = rgba(PAL[rp.c2 ?? rp.c], al * 0.25)
      sctx.lineWidth = 1
      sctx.beginPath()
      sctx.arc(rp.x, rp.y, Math.max(0.01, rp.r * 0.82), 0, TAU)
      sctx.stroke()
    }

    // nodes
    for (const n of nodes) {
      const col = PAL[n.c]
      const f = n.f
      const appear = ap
      const pr = n.r * (1 + 0.16 * n.b) * (0.3 + 0.7 * appear)
      const gl = n.glow
      const size = n.r * (8 + 4 * gl + 1.4 * breath + 2 * n.hv) * (0.4 + 0.6 * appear)
      const a = (0.28 + 0.72 * f) * (0.55 + 0.5 * gl) * appear
      spr(n.c, n.x, n.y, size, a)
      spr(n.c, n.x, n.y, size * 0.45, a * 0.8)

      // membrane rings
      sctx.strokeStyle = rgba(col, 0.16 * f * appear * (1 + gl))
      sctx.lineWidth = 0.8
      sctx.beginPath()
      sctx.arc(n.x, n.y, Math.max(0.01, pr * (2.1 + 0.5 * n.b)), 0, TAU)
      sctx.stroke()

      sctx.strokeStyle = rgba(col, 0.5 * f * appear)
      sctx.beginPath()
      sctx.arc(n.x, n.y, Math.max(0.01, pr * 1.15), 0, TAU)
      sctx.stroke()

      // core
      sctx.fillStyle = `rgba(255,255,255,${clamp((0.55 + 0.45 * f + gl * 0.3) * appear, 0, 1).toFixed(3)})`
      sctx.beginPath()
      sctx.arc(n.x, n.y, Math.max(0.8, pr * 0.5), 0, TAU)
      sctx.fill()

      // hover rings (clamped to prevent IndexSizeError)
      if (n.hv > 0.02) {
        const hv = ease(n.hv)
        sctx.setLineDash([2, 7])
        sctx.lineDashOffset = -T * 16
        sctx.strokeStyle = rgba(col, 0.7 * hv)
        sctx.lineWidth = 1.2
        sctx.beginPath()
        sctx.arc(n.x, n.y, Math.max(0.01, (pr * 2.6 + 10) * hv), 0, TAU)
        sctx.stroke()
        sctx.setLineDash([])
        sctx.strokeStyle = rgba(col, 0.25 * hv)
        sctx.lineWidth = 1
        sctx.beginPath()
        sctx.arc(n.x, n.y, Math.max(0.01, (pr * 4 + 14) * hv + Math.sin(T * 3) * 2), 0, TAU)
        sctx.stroke()
      }

      // idle micro label
      if (n.r > 5.2) {
        const la = 0.3 * f * ap2 * (hov ? (n === hov ? 0 : 0.5) : 1)
        if (la > 0.01) {
          sctx.font = '300 10px "Inter","PingFang SC",system-ui,sans-serif'
          if ('letterSpacing' in sctx) (sctx as any).letterSpacing = '2px'
          sctx.fillStyle = `rgba(214,230,255,${la.toFixed(3)})`
          sctx.fillText(n.name.toUpperCase(), n.x + pr * 2.4 + 6, n.y + 3)
        }
      }
    }

    // connector to card
    if (hov && cardShown && !isCardHovered) {
      const n = hov
      const ax = cardRight ? cardX : cardX + cw
      const ay = cardY + 30
      const g = sctx.createLinearGradient(n.x, n.y, ax, ay)
      g.addColorStop(0, rgba(PAL[n.c], 0.6 * n.hv))
      g.addColorStop(1, rgba(PAL[n.c], 0.05))
      sctx.strokeStyle = g
      sctx.lineWidth = 1
      sctx.beginPath()
      sctx.moveTo(n.x, n.y)
      sctx.quadraticCurveTo((n.x + ax) / 2, n.y, ax, ay)
      sctx.stroke()
    }

    // sparks
    for (const s of sparks) {
      const u = s.l / s.m
      const al = Math.pow(1 - u, 1.5)
      const col = PAL[s.c]
      sctx.strokeStyle = rgba(col, al * 0.6)
      sctx.lineWidth = s.sz * 0.35 * (1 - u * 0.5)
      sctx.beginPath()
      sctx.moveTo(s.x, s.y)
      sctx.lineTo(s.x - s.vx * 3, s.y - s.vy * 3)
      sctx.stroke()
      spr(s.c, s.x, s.y, s.sz * 4.5, al * 0.85)
    }

    // cursor (hidden when hovering login card so form cursor stays crisp)
    if (active && !isCardHovered) {
      const tr = hov ? 26 + hov.r * 1.2 : 11
      ringR += (tr - ringR) * 0.15
      sctx.strokeStyle = 'rgba(230,245,255,.55)'
      sctx.lineWidth = 1
      sctx.beginPath()
      sctx.arc(sx, sy, Math.max(0.01, ringR), 0, TAU)
      sctx.stroke()
      spr(0, sx, sy, 70 + msp * 2, 0.22)
      sctx.fillStyle = 'rgba(255,255,255,.95)'
      sctx.beginPath()
      sctx.arc(mx, my, 1.8, 0, TAU)
      sctx.fill()
    }
    sctx.globalAlpha = 1

    /* --- 2-stage downsampled bloom + additive composite (1:1 original) --- */
    b1x.clearRect(0, 0, b1.width, b1.height)
    b1x.drawImage(sc, 0, 0, b1.width, b1.height)
    b2x.clearRect(0, 0, b2.width, b2.height)
    b2x.drawImage(b1, 0, 0, b2.width, b2.height)

    dctx.globalCompositeOperation = 'lighter'
    dctx.globalAlpha = 1
    dctx.drawImage(sc, 0, 0, W, H)
    dctx.globalAlpha = 0.5
    dctx.drawImage(b1, 0, 0, W, H)
    dctx.globalAlpha = 0.75
    dctx.drawImage(b2, 0, 0, W, H)
    dctx.globalAlpha = 1
    dctx.globalCompositeOperation = 'source-over'

    updateCard()
    if (sig !== sigShown && ((T * 60) | 0) % 6 === 0) {
      sigShown = sig
      sigEl!.textContent = String(sig).padStart(4, '0')
    }
  }

  /* ---------- main loop (fixed 60Hz, 1:1 original) ---------- */
  resize()
  build()
  let last = performance.now()
  let acc = 0
  let rafId = 0

  function loop(now: number) {
    rafId = window.requestAnimationFrame(loop)
    let d = (now - last) / 1000
    last = now
    if (d > 0.1) d = 0.1
    acc += d
    let k = 0
    while (acc >= 1 / 60 && k < 4) {
      step()
      acc -= 1 / 60
      k++
    }
    if (k === 4) acc = 0
    render()
  }
  rafId = window.requestAnimationFrame(loop)

  cleanupFn = () => {
    window.cancelAnimationFrame(rafId)
    window.clearTimeout(rzT)
    if (touchTimer) window.clearTimeout(touchTimer)
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerdown', onDown)
    window.removeEventListener('pointerleave', onLeave)
    window.removeEventListener('resize', onResize)
  }
})

onBeforeUnmount(() => {
  cleanupFn?.()
  cleanupFn = null
})
</script>

<style scoped>
.lumen-root {
  position: fixed;
  inset: 0;
  background: #04050c;
  overflow: hidden;
  color: #dfe8ff;
  z-index: 0;
  font-family: 'Inter', 'SF Pro Display', 'Helvetica Neue', 'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif;
}

.lumen-root.lumen-hide-cursor,
.lumen-root.lumen-hide-cursor #c {
  cursor: none;
}

#c {
  position: fixed;
  inset: 0;
  width: 100%;
  height: 100%;
  touch-action: none;
  display: block;
}

#grain {
  position: fixed;
  inset: -120px;
  pointer-events: none;
  opacity: 0.05;
  mix-blend-mode: screen;
  animation: grain 1.1s steps(6) infinite;
}

@keyframes grain {
  0% { transform: translate(0, 0); }
  17% { transform: translate(-37px, 21px); }
  34% { transform: translate(29px, -44px); }
  51% { transform: translate(-18px, -12px); }
  68% { transform: translate(42px, 33px); }
  85% { transform: translate(-26px, 48px); }
  100% { transform: translate(0, 0); }
}

#vig {
  position: fixed;
  inset: 0;
  pointer-events: none;
  background: radial-gradient(ellipse at 50% 46%, transparent 42%, rgba(2, 2, 9, 0.55) 80%, rgba(1, 1, 5, 0.9) 100%);
}

.hud {
  position: fixed;
  pointer-events: none;
  z-index: 5;
  opacity: 0;
  animation: hudIn 2.4s 1.2s cubic-bezier(0.2, 0.8, 0.2, 1) forwards;
  font-size: 10px;
  letter-spacing: 0.28em;
  text-transform: uppercase;
  color: rgba(200, 220, 255, 0.45);
}

@keyframes hudIn {
  to {
    opacity: 1;
  }
}

.tl {
  left: 34px;
  top: 30px;
}

.brand {
  font-size: 22px;
  font-weight: 200;
  letter-spacing: 0.75em;
  color: rgba(235, 245, 255, 0.92);
  text-shadow: 0 0 22px rgba(96, 240, 255, 0.55), 0 0 60px rgba(150, 110, 255, 0.35);
}

.tag {
  margin-top: 10px;
  letter-spacing: 0.2em;
  text-transform: none;
  font-size: 11px;
}

.br {
  right: 34px;
  bottom: 28px;
  text-align: right;
}

.br b {
  display: inline-block;
  min-width: 44px;
  font-weight: 300;
  font-size: 15px;
  letter-spacing: 0.12em;
  color: rgba(235, 245, 255, 0.9);
  text-shadow: 0 0 14px rgba(255, 110, 200, 0.7);
}

#card {
  position: fixed;
  left: 0;
  top: 0;
  width: 240px;
  box-sizing: border-box;
  padding: 17px 19px 16px;
  border-radius: 20px;
  pointer-events: none;
  opacity: 0;
  z-index: 6;
  --c: 96, 240, 255;
  background: linear-gradient(140deg, rgba(255, 255, 255, 0.11), rgba(255, 255, 255, 0.03) 60%, rgba(var(--c), 0.05));
  border: 1px solid rgba(255, 255, 255, 0.13);
  -webkit-backdrop-filter: blur(22px) saturate(170%);
  backdrop-filter: blur(22px) saturate(170%);
  box-shadow:
    0 24px 60px -22px rgba(0, 0, 0, 0.8),
    0 0 44px -14px rgba(var(--c), 0.75),
    inset 0 1px 0 rgba(255, 255, 255, 0.2);
  transition: opacity 0.5s cubic-bezier(0.2, 0.8, 0.2, 1);
  will-change: transform, opacity;
}

#card.show {
  opacity: 1;
}

#card .inner {
  transform: translateY(8px) scale(0.975);
  transition: transform 0.8s cubic-bezier(0.16, 1, 0.3, 1);
}

#card.show .inner {
  transform: none;
}

#card .k {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 9px;
  letter-spacing: 0.3em;
  color: rgba(225, 238, 255, 0.55);
  text-transform: uppercase;
}

#card .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: rgb(var(--c));
  box-shadow: 0 0 10px 2px rgba(var(--c), 0.9);
  animation: bp 2.4s ease-in-out infinite;
}

@keyframes bp {
  50% {
    transform: scale(1.7);
    opacity: 0.55;
  }
}

#card h2 {
  margin: 12px 0 4px;
  font-size: 28px;
  font-weight: 200;
  letter-spacing: 0.06em;
  color: #fff;
  text-shadow: 0 0 24px rgba(var(--c), 0.8);
}

#card p {
  margin: 0 0 14px;
  font-size: 12px;
  line-height: 1.6;
  color: rgba(225, 236, 255, 0.62);
  letter-spacing: 0.04em;
}

#card .bar {
  height: 2px;
  border-radius: 2px;
  background: rgba(255, 255, 255, 0.1);
  overflow: hidden;
  margin-bottom: 12px;
}

#card .bar b {
  display: block;
  height: 100%;
  width: 50%;
  background: linear-gradient(90deg, rgba(var(--c), 0.2), rgb(var(--c)), #fff);
  box-shadow: 0 0 10px rgb(var(--c));
}

#card .row {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  font-size: 10px;
  letter-spacing: 0.18em;
  text-transform: uppercase;
  color: rgba(210, 226, 255, 0.4);
  padding: 3px 0;
}

#card .row em {
  font-style: normal;
  color: rgba(240, 247, 255, 0.88);
  letter-spacing: 0.08em;
  text-transform: none;
  text-align: right;
  font-size: 11px;
}

@media (max-width: 640px) {
  .tl {
    left: 20px;
    top: 20px;
  }
  .brand {
    font-size: 17px;
  }
  .br {
    right: 20px;
    bottom: 20px;
  }
}
</style>
