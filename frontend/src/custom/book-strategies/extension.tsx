import { lazy } from 'react'
import { LibraryBig } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const BookStrategiesPage = lazy(() => import('./Page').then(module => ({ default: module.BookStrategiesPage })))

const extension: FrontendExtension = {
  id: 'official.book-strategies',
  apiVersion: 1,
  routes: [{ id: 'book-strategies', path: '/book-strategies', component: BookStrategiesPage }],
  navigation: [{ id: 'book-strategies', routeId: 'book-strategies', label: '书籍策略', icon: LibraryBig, order: 525 }],
}

export default extension
