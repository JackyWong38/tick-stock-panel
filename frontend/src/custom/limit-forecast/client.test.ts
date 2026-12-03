import { afterEach, expect, it, vi } from 'vitest'
import { formatForecastProbability, getForecastReview, getLiveForecast, getPreviousForecastReview, limitForecastKeys } from './client'

afterEach(() => vi.unstubAllGlobals())

it('encodes symbols and a selected review date in the local API requests', async () => {
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(new Response('{"rows":[],"requested":[]}'))
    .mockResolvedValueOnce(new Response('{"rows":[],"dates":[]}'))
    .mockResolvedValueOnce(new Response('{"rows":[],"dates":[]}'))
  vi.stubGlobal('fetch', fetchMock)

  await getLiveForecast(['600000.SH', '000001.SZ'])
  await getForecastReview('2026-11-30')
  await getPreviousForecastReview()

  expect(fetchMock.mock.calls[0][0]).toBe('/api/custom/limit-forecast/live?symbols=600000.SH%2C000001.SZ')
  expect(fetchMock.mock.calls[1][0]).toBe('/api/custom/limit-forecast/review?date=2026-11-30')
  expect(fetchMock.mock.calls[2][0]).toBe('/api/custom/limit-forecast/review?previous=true')
})

it('keeps cache keys scoped to symbols and review dates', () => {
  expect(limitForecastKeys.live(['600000.SH'])).not.toEqual(limitForecastKeys.live(['000001.SZ']))
  expect(limitForecastKeys.review('2026-11-28')).not.toEqual(limitForecastKeys.review('2026-11-30'))
  expect(limitForecastKeys.review()).toContain('latest')
  expect(limitForecastKeys.previousReview()).not.toEqual(limitForecastKeys.review())
})

it('formats only finite probabilities', () => {
  expect(formatForecastProbability(0.4)).toBe('40.0%')
  expect(formatForecastProbability(null)).toBeNull()
  expect(formatForecastProbability(Number.NaN)).toBeNull()
})
