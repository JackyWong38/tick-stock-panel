import { lazy } from 'react'
import { ChartNoAxesCombined } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

export const LimitForecast = lazy(() => import('./Page').then(module => ({ default: module.LimitForecast })))

const extension: FrontendExtension = {
  id: 'official.limit-forecast',
  apiVersion: 1,
  routes: [{ id: 'limit-forecast', path: '/limit-forecast', component: LimitForecast }],
  navigation: [{ id: 'limit-forecast', routeId: 'limit-forecast', label: '涨停预测', icon: ChartNoAxesCombined }],
}

export default extension
