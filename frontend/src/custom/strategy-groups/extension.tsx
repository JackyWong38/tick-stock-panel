import { lazy } from 'react'
import { BookOpen } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const StrategyGroupsPage = lazy(() => import('./Page').then(module => ({ default: module.StrategyGroupsPage })))

const extension: FrontendExtension = {
  id: 'official.strategy-groups',
  apiVersion: 1,
  routes: [{ id: 'strategy-groups', path: '/strategy-groups', component: StrategyGroupsPage }],
  navigation: [{ id: 'strategy-groups', routeId: 'strategy-groups', label: '策略组', icon: BookOpen, order: 530 }],
}

export default extension
