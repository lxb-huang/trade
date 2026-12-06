<template>
  <svg
    viewBox="0 0 64 64"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    :class="svgClass"
    aria-label="海龟交易法则图标"
  >
    <defs>
      <linearGradient :id="`${uid}-shell`" x1="14" y1="24" x2="43" y2="38" gradientUnits="userSpaceOnUse">
        <stop offset="0%" :stop-color="palette.shellStart" />
        <stop offset="55%" :stop-color="palette.shellMid" />
        <stop offset="100%" :stop-color="palette.shellEnd" />
      </linearGradient>
      <linearGradient :id="`${uid}-body`" x1="28" y1="54" x2="56" y2="18" gradientUnits="userSpaceOnUse">
        <stop offset="0%" :stop-color="palette.bodyStart" />
        <stop offset="55%" :stop-color="palette.bodyMid" />
        <stop offset="100%" :stop-color="palette.bodyEnd" />
      </linearGradient>
      <linearGradient :id="`${uid}-wave`" x1="6" y1="38" x2="59" y2="16" gradientUnits="userSpaceOnUse">
        <stop offset="0%" :stop-color="palette.accent" stop-opacity="0.25" />
        <stop offset="55%" :stop-color="palette.accent" stop-opacity="0.95" />
        <stop offset="100%" :stop-color="palette.bodyEnd" stop-opacity="0.45" />
      </linearGradient>
      <clipPath :id="`${uid}-shell-clip`">
        <path
          d="M15.5 36.2C16.4 29.8 23.6 23.4 31.8 22.8C36.6 22.4 40.3 24.4 41.6 27.6C38.2 31.5 31.4 35.6 23.8 37.5C20.2 38.4 17.2 38 15.5 36.2Z"
        />
      </clipPath>
    </defs>

    <!-- 书封经典的趋势曲线（穿行龟腹并向右上跃起） -->
    <path
      d="M5 35.5C11.5 35.2 15.8 43 24.8 42.6C34.2 42.1 39.2 13.5 47.4 13.2C52.6 13 54.4 20.5 59.5 21.5"
      :stroke="`url(#${uid}-wave)`"
      stroke-width="1.35"
      stroke-linecap="round"
    />

    <!-- 后左鳍（书封左尾端伸展） -->
    <path
      d="M17.5 36.4L9.2 40.8C7.8 41.6 8.3 43.4 9.9 43L18.4 39.2Z"
      :fill="`url(#${uid}-body)`"
      fill-opacity="0.92"
    />

    <!-- 腹侧后短鳍 -->
    <path
      d="M20.2 37.8C19.8 40.5 21.3 42.7 23.4 42.6C25.1 42.5 25.8 40.4 25.4 37.9Z"
      :fill="`url(#${uid}-body)`"
      fill-opacity="0.72"
    />

    <!-- 远侧前鳍（右前方向下舒展） -->
    <path
      d="M42.8 30.8C44.5 34.4 43.9 40.8 41.6 45.2C40.9 46.5 39.7 46 39.8 44.5C40.1 40.5 40.2 35.8 39.2 32.8Z"
      :fill="`url(#${uid}-body)`"
      fill-opacity="0.78"
    />

    <!-- 龟颈与昂首向右上游动的头部 -->
    <path
      d="M36.5 30.2C40.5 27.6 44.2 24.1 47.6 21.5C50.4 19.3 53.7 19.1 55.6 20.7C57.1 22 57.1 23.9 55.7 25.2C53.6 27.2 49.4 28.1 45.5 30.1C43.1 31.3 40.8 33.4 38.2 35.1C33.4 38.2 27.2 39.8 22.1 38.6C27.5 36.8 32.8 33.6 36.5 30.2Z"
      :fill="`url(#${uid}-body)`"
    />

    <!-- 主前长鳍（海龟交易法则书封最具辨识度的弧形长鳍） -->
    <path
      d="M37.4 33.8C38.6 39.2 36.7 46.8 32.1 53.2C30.9 54.8 29.1 54.4 29.3 52.5C29.9 46.8 31.2 40.6 33.4 35.4Z"
      :fill="`url(#${uid}-body)`"
    />
    <!-- 长鳍斑纹高光 -->
    <path
      d="M35.5 37.8C34.4 41.6 33.2 45.8 31.4 49.6"
      :stroke="palette.highlight"
      stroke-width="1.15"
      stroke-linecap="round"
      stroke-dasharray="2.1 2.2"
      stroke-opacity="0.8"
    />

    <!-- 流线型拱形龟壳（致敬书封量化行情数字龟甲） -->
    <path
      d="M15.5 36.2C16.4 29.8 23.6 23.4 31.8 22.8C36.6 22.4 40.3 24.4 41.6 27.6C38.2 31.5 31.4 35.6 23.8 37.5C20.2 38.4 17.2 38 15.5 36.2Z"
      :fill="`url(#${uid}-shell)`"
      :stroke="palette.accent"
      stroke-width="0.95"
    />

    <!-- 龟甲内部微缩量化数据矩阵纹理 -->
    <g :clip-path="`url(#${uid}-shell-clip)`" stroke-linecap="round">
      <line x1="18" y1="30.5" x2="39" y2="24.2" :stroke="palette.highlight" stroke-width="0.9" stroke-dasharray="2.4 2.2" stroke-opacity="0.72" />
      <line x1="17" y1="33.8" x2="40" y2="27.2" :stroke="palette.accent" stroke-width="0.95" stroke-dasharray="3.2 2" stroke-opacity="0.85" />
      <line x1="19" y1="36.6" x2="38" y2="30.8" :stroke="palette.highlight" stroke-width="0.85" stroke-dasharray="1.8 2.2" stroke-opacity="0.65" />
    </g>

    <!-- 眼睛与头部微光细节 -->
    <circle cx="52.4" cy="21.6" r="1.15" fill="#060a18" />
    <circle cx="52.7" cy="21.3" r="0.45" fill="#ffffff" />
  </svg>
</template>

<script setup lang="ts">
import { computed, useId } from 'vue'

const props = withDefaults(
  defineProps<{
    variant?: 'lumen' | 'emerald'
    svgClass?: string
  }>(),
  {
    variant: 'lumen',
    svgClass: 'w-8 h-8',
  },
)

const uid = useId().replace(/[^a-zA-Z0-9_-]/g, '')

const palette = computed(() =>
  props.variant === 'emerald'
    ? {
        shellStart: '#0f2933',
        shellMid: '#134e4a',
        shellEnd: '#10b981',
        bodyStart: '#34d399',
        bodyMid: '#6ee7b7',
        bodyEnd: '#d1fae5',
        accent: '#34d399',
        highlight: '#ecfdf5',
      }
    : {
        shellStart: '#1b244a',
        shellMid: '#3730a3',
        shellEnd: '#38bdf8',
        bodyStart: '#a78bfa',
        bodyMid: '#67e8f9',
        bodyEnd: '#e0faff',
        accent: '#60f0ff',
        highlight: '#f0f9ff',
      },
)
</script>
