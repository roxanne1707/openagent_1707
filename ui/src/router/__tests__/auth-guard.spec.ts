import { describe, expect, it, vi } from 'vitest'
import router, { getAuthGuardRedirect } from '@/router'
import auth from '@/utils/auth'

describe('PayRecon landing page', () => {
  it('opens the workbench by default and keeps explicit chat links intact', async () => {
    vi.spyOn(auth, 'isLogin').mockReturnValue(true)
    await router.push('/')
    expect(router.currentRoute.value.fullPath).toBe('/payrecon')
    await router.push('/home?conversation_id=chat-a')
    expect(router.currentRoute.value.fullPath).toBe('/home?conversation_id=chat-a')
    await router.push('/auth/login')
    expect(router.currentRoute.value.fullPath).toBe('/payrecon')
    await router.push('/home')
    expect(router.currentRoute.value.name).toBe('pages-home')
  })

  it('prompts for login without exposing the workbench and preserves the original URL', async () => {
    const loggedIn = vi.spyOn(auth, 'isLogin').mockReturnValue(false)
    await router.push('/')
    expect(router.currentRoute.value.path).toBe('/home')
    expect(router.currentRoute.value.query).toEqual({ login: '1', redirect: '/payrecon' })
    const target = '/payrecon/benchmark?group=demo#results'
    await router.push(target)
    expect(router.currentRoute.value.query).toEqual({ login: '1', redirect: target })
    const prompt = router.currentRoute.value.fullPath
    loggedIn.mockReturnValue(true)
    await router.push('/home')
    await router.push(prompt)
    expect(router.currentRoute.value.fullPath).toBe(target)
  })
})

describe('getAuthGuardRedirect', () => {
  it('allows public routes for anonymous users', () => {
    expect(
      getAuthGuardRedirect({
        routeName: 'pages-home',
        isLoggedIn: false,
      }),
    ).toBeNull()
  })

  it('allows anonymous users to access skills marketplace route', () => {
    expect(
      getAuthGuardRedirect({
        routeName: 'store-skills-list',
        isLoggedIn: false,
      }),
    ).toBeNull()
  })

  it('allows anonymous users to access login-prompt workspace routes', () => {
    expect(
      getAuthGuardRedirect({
        routeName: 'space-apps-list',
        isLoggedIn: false,
      }),
    ).toBeNull()

    expect(
      getAuthGuardRedirect({
        routeName: 'openapi-api-keys-list',
        isLoggedIn: false,
      }),
    ).toBeNull()
  })

  it('redirects anonymous users away from private workspace detail routes', () => {
    expect(
      getAuthGuardRedirect({
        routeName: 'space-apps-detail',
        isLoggedIn: false,
      }),
    ).toEqual({ path: '/home' })

    expect(
      getAuthGuardRedirect({
        routeName: 'space-workflows-detail',
        isLoggedIn: false,
      }),
    ).toEqual({ path: '/home' })
  })

  it('redirects anonymous users away from unnamed private routes by default', () => {
    expect(
      getAuthGuardRedirect({
        routeName: '',
        isLoggedIn: false,
      }),
    ).toEqual({ path: '/home' })
  })

  it('allows authenticated users to access private routes', () => {
    expect(
      getAuthGuardRedirect({
        routeName: 'space-apps-detail',
        isLoggedIn: true,
      }),
    ).toBeNull()
  })
})
