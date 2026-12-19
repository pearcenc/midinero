import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from './App.vue'
import { router } from './router'
import { openLiveUpdates } from './stores/dataSync'
import { useGridLayoutsStore } from './stores/gridLayouts'
import { useIdentityStore } from './stores/identity'

import '@/styles/theme.css'

const app = createApp(App)
const pinia = createPinia()
app.use(pinia).use(router)
const liveUpdates = openLiveUpdates(pinia)
app.onUnmount(liveUpdates.close)

// Resolve identity before any view renders (#0372), and the open file's grid
// layouts so no grid draws its defaults first (#0437). A desktop file switch
// reloads the window, which loads the new file's layouts the same way.
void liveUpdates.ready
  .then(() =>
    Promise.all([useIdentityStore(pinia).load(), useGridLayoutsStore(pinia).load()]),
  )
  .then(() => app.mount('#app'))
