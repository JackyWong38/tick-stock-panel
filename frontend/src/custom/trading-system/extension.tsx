import { lazy } from 'react'
import { ClipboardList } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const TradingSystemPage = lazy(() => import('./Page').then(module => ({ default: module.TradingSystemPage })))

const extension: FrontendExtension = {
  id: 'official.trading-system',
  apiVersion: 1,
  routes: [{ id: 'trading-system', path: '/trading-system', component: TradingSystemPage }],
  navigation: [{ id: 'trading-system', routeId: 'trading-system', label: '交易体系', icon: ClipboardList, order: 550 }],
}

export default extension
