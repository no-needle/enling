import { createRouter, createWebHistory } from 'vue-router'
import { getJwt, hasPerm, isLoggedIn } from './auth'
import Overview from './views/Overview.vue'
import AppsView from './views/AppsView.vue'
import DevicesView from './views/DevicesView.vue'
import ShopsView from './views/ShopsView.vue'
import DispatchView from './views/DispatchView.vue'
import ProductView from './views/ProductView.vue'
import LogsView from './views/LogsView.vue'
import LoginView from './views/LoginView.vue'
import UsersView from './views/UsersView.vue'
import RolesView from './views/RolesView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
    { path: '/', name: 'overview', component: Overview, meta: { perm: 'dashboard:read' } },
    { path: '/apps', name: 'apps', component: AppsView, meta: { perm: 'app:read' } },
    { path: '/devices', name: 'devices', component: DevicesView, meta: { perm: 'device:read' } },
    { path: '/shops', name: 'shops', component: ShopsView, meta: { perm: 'shop:read' } },
    { path: '/dispatch', name: 'dispatch', component: DispatchView, meta: { perm: 'dispatch:read' } },
    { path: '/product', name: 'product', component: ProductView, meta: { perm: 'product:read' } },
    { path: '/logs', name: 'logs', component: LogsView, meta: { perm: 'log:read' } },
    { path: '/users', name: 'users', component: UsersView, meta: { perm: 'user:admin' } },
    { path: '/roles', name: 'roles', component: RolesView, meta: { perm: 'role:admin' } },
    { path: '/iam', redirect: '/users' },
  ],
})

router.beforeEach((to) => {
  if (to.meta?.public) {
    if (isLoggedIn() && to.path === '/login') return '/'
    return true
  }
  const gatewayToken = localStorage.getItem('taskhub_token') || ''
  if (!getJwt() && !gatewayToken) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  if (!getJwt()) {
    return true
  }
  const need = to.meta?.perm
  if (need && !hasPerm(need)) {
    return '/'
  }
  return true
})

export default router
