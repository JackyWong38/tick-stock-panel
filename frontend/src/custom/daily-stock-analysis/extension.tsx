import { lazy } from 'react'
import { ChartNoAxesCombined } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const DailyStockAnalysis = lazy(() => import('./Page').then(m => ({ default: m.DailyStockAnalysis })))

const extension: FrontendExtension = {
  id: 'tsp.daily-stock-analysis',
  apiVersion: 1,
  routes: [{ id: 'daily-stock-analysis', path: '/daily-stock-analysis', component: DailyStockAnalysis }],
  navigation: [{ id: 'daily-stock-analysis', routeId: 'daily-stock-analysis', label: '每日股票分析', icon: ChartNoAxesCombined }],
}

export default extension
