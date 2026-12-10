import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from './App.vue'
import { router } from './router'
import { useGridLayoutsStore } from './stores/gridLayouts'
import { useIdentityStore } from './stores/identity'

import '@/styles/theme.css'

const app = createApp(App)
const pinia = createPinia()
app.use(pinia).use(router)

// Resolve identity before any view renders (#0372), and the open file's grid
// layouts so no grid draws its defaults first (#0437). A desktop file switch
// reloads the window, which loads the new file's layouts the same way.
void Promise.all([
  useIdentityStore(pinia).load(),
  useGridLayoutsStore(pinia).load(),
]).then(() => app.mount('#app'))
