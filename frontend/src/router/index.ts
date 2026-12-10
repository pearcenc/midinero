import { createRouter, createWebHistory } from 'vue-router'

import AccountsView from '@/views/AccountsView.vue'
import BillsView from '@/views/BillsView.vue'
import BudgetView from '@/views/BudgetView.vue'
import ChatHistoryView from '@/views/ChatHistoryView.vue'
import ForecastView from '@/views/ForecastView.vue'
import ImportMoneyView from '@/views/ImportMoneyView.vue'
import ImportView from '@/views/ImportView.vue'
import LedgerSearchView from '@/views/LedgerSearchView.vue'
import LedgerView from '@/views/LedgerView.vue'
import ReportView from '@/views/ReportView.vue'
import SettingsView from '@/views/SettingsView.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/reports/session/:sessionId',
      name: 'session-report',
      component: ReportView,
    },
    { path: '/', redirect: '/accounts' },
    { path: '/budget', name: 'budget', component: BudgetView },
    {
      path: '/accounts',
      name: 'accounts',
      component: AccountsView,
    },
    {
      path: '/bills',
      name: 'bills',
      component: BillsView,
    },
    {
      path: '/forecast',
      name: 'forecast',
      component: ForecastView,
    },
    {
      path: '/chat-history',
      name: 'chat-history',
      component: ChatHistoryView,
    },
    {
      path: '/accounts/:id',
      name: 'ledger',
      component: LedgerView,
      props: true,
    },
    {
      path: '/ledger/search',
      name: 'ledger-search',
      component: LedgerSearchView,
    },
    {
      path: '/import',
      name: 'import',
      component: ImportView,
    },
    {
      path: '/import-money',
      name: 'import-money',
      component: ImportMoneyView,
    },
    {
      path: '/settings',
      name: 'settings',
      component: SettingsView,
    },
  ],
})
