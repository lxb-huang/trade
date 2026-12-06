import { createApp } from 'vue'
import { createPinia } from 'pinia'
import './style.css'
import App from './App.vue'
import { bindVueApp } from './plugins/elementPlus'

const app = createApp(App)
bindVueApp(app)
app.use(createPinia())
app.mount('#app')
