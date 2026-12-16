import { lazy } from 'react'
import type { FrontendExtension } from '@/extensions/types'
import { UsersRound } from 'lucide-react'

const Bagholder50Page = lazy(() => import('./Page').then(module => ({ default: module.Bagholder50Page })))

const extension: FrontendExtension = {
  id: 'official.bagholder50',
  apiVersion: 1,
  routes: [{ id: 'bagholder50', path: '/bagholder50', component: Bagholder50Page }],
  navigation: [{ id: 'bagholder50', routeId: 'bagholder50', label: '韭菜50', icon: UsersRound, order: 320 }],
}

export default extension
