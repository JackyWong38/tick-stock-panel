import { lazy } from 'react'
import { Telescope } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const InvestmentReviewPage = lazy(() => import('./Page').then(module => ({ default: module.InvestmentReviewPage })))

const extension: FrontendExtension = {
  id: 'official.investment-review',
  apiVersion: 1,
  routes: [{ id: 'investment-review', path: '/investment-review', component: InvestmentReviewPage }],
  navigation: [{ id: 'investment-review', routeId: 'investment-review', label: '投资经典点评', icon: Telescope, order: 520 }],
}

export default extension
