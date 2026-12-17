import { createApp } from 'vue'
import ElementPlus from 'element-plus'
// Element Plus 内置中文语言包，统一分页、搜索空状态和时间选择器的文案。
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import App from './App.vue'
import router from './router'

createApp(App).use(router).use(ElementPlus, { locale: zhCn }).mount('#app')
