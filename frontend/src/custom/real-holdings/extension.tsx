import { lazy } from 'react'
import { BriefcaseBusiness } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const RealHoldingsPage = lazy(() => import('./Page').then(module => ({ default: module.RealHoldingsPage })))

const extension: FrontendExtension = {
  id: 'official.real-holdings',
  apiVersion: 1,
  routes: [{ id: 'real-holdings', path: '/real-holdings', component: RealHoldingsPage }],
  navigation: [{ id: 'real-holdings', routeId: 'real-holdings', label: '真实持仓', icon: BriefcaseBusiness, order: 510 }],
}

export default extension
