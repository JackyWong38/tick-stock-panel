import { lazy } from 'react'
import { ListChecks } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const StrategyReviewPage = lazy(() => import('./Page').then(m => ({ default: m.StrategyReviewPage })))

const extension: FrontendExtension = {
  id: 'official.strategy-review',
  apiVersion: 1,
  routes: [
    { id: 'strategy-review', path: '/strategy-review', component: StrategyReviewPage },
  ],
  navigation: [
    { id: 'strategy-review', routeId: 'strategy-review', label: '策略复盘', icon: ListChecks, order: 500 },
  ],
}

export default extension
