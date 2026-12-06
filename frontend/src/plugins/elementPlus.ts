import type { App } from 'vue'

let appRef: App | null = null
let loadPromise: Promise<void> | null = null

export function bindVueApp(app: App): void {
  appRef = app
}

/**
 * 按需异步加载 Element Plus（仅在已登录进入控制台时加载，登录页首屏 0 阻塞）。
 */
export function ensureElementPlus(): Promise<void> {
  if (!loadPromise) {
    loadPromise = (async () => {
      const [ep] = await Promise.all([
        import('element-plus'),
        import('element-plus/dist/index.css'),
        import('element-plus/theme-chalk/dark/css-vars.css'),
      ])
      if (!appRef) return
      const components = [
        ep.ElAlert,
        ep.ElButton,
        ep.ElCheckbox,
        ep.ElDialog,
        ep.ElDrawer,
        ep.ElForm,
        ep.ElFormItem,
        ep.ElIcon,
        ep.ElInput,
        ep.ElInputNumber,
        ep.ElOption,
        ep.ElRadioButton,
        ep.ElRadioGroup,
        ep.ElSelect,
        ep.ElSwitch,
        ep.ElTable,
        ep.ElTableColumn,
        ep.ElTag,
      ]
      for (const comp of components) {
        appRef.use(comp)
      }
      appRef.use(ep.ElLoading)
    })()
  }
  return loadPromise
}
