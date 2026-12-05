import { expect, it, vi } from 'vitest'

it('通过扩展注册表注册策略组路由与导航', async () => {
  vi.resetModules()
  const registry = await import('@/extensions/registry')
  const module = await import('./extension')
  await registry.loadFrontendExtensions({
    'strategy-groups': () => Promise.resolve(module),
  })
  // 代表性核心保留路径；完整集合在 router.tsx 中维护。
  registry.finalizeFrontendExtensions(new Set(['/', '/onboarding', '/login', '/watchlist', '/screener', '/settings']))
  expect(registry.getFrontendExtensionLoadErrors()).toEqual([])
  const route = registry.getFrontendExtensionRoutes().find(item => item.path === '/strategy-groups')
  expect(route).toMatchObject({ id: 'strategy-groups', extensionId: 'official.strategy-groups' })
  const navigation = registry.getFrontendExtensionNavigation()
  expect(navigation).toEqual(expect.arrayContaining([
    expect.objectContaining({
      id: 'strategy-groups',
      label: '策略组',
      extensionId: 'official.strategy-groups',
    }),
  ]))
})
