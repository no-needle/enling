import { createRouter, createWebHistory } from 'vue-router'
import Overview from './views/Overview.vue'
import AppsView from './views/AppsView.vue'
import DevicesView from './views/DevicesView.vue'
import ShopsView from './views/ShopsView.vue'
import DispatchView from './views/DispatchView.vue'
import ProductView from './views/ProductView.vue'
import LogsView from './views/LogsView.vue'

export default createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/apps', name: 'apps', component: AppsView },
    { path: '/devices', name: 'devices', component: DevicesView },
    { path: '/shops', name: 'shops', component: ShopsView },
    { path: '/dispatch', name: 'dispatch', component: DispatchView },
    { path: '/product', name: 'product', component: ProductView },
    { path: '/logs', name: 'logs', component: LogsView },
  ],
})
