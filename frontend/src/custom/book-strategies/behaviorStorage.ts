export type ReviewPeriod = 'monthly' | 'annual' | 'decision'

export interface BehaviorPlan {
  horizon: string
  enoughLine: string
  minimumBoundary: string
  protectedValues: string
  ownGame: string
  pressureSignals: string
  pressureResponse: string
  cooldownRule: string
}

export interface BehaviorReviewRecord {
  id: string
  period: ReviewPeriod
  date: string
  title: string
  notes: string
  checks: string[]
  createdAt: number
  updatedAt: number
}

export interface BehaviorReviewState {
  version: 1
  plan: BehaviorPlan
  reviews: BehaviorReviewRecord[]
}

export const BEHAVIOR_REVIEW_STORAGE_KEY = 'book-strategies.behavior-review.v1'

const emptyPlan = (): BehaviorPlan => ({
  horizon: '', enoughLine: '', minimumBoundary: '', protectedValues: '', ownGame: '',
  pressureSignals: '', pressureResponse: '', cooldownRule: '',
})

export const emptyBehaviorReviewState = (): BehaviorReviewState => ({ version: 1, plan: emptyPlan(), reviews: [] })

type StorageLike = Pick<Storage, 'getItem' | 'setItem'>

function browserStorage(): StorageLike | undefined {
  try { return typeof window === 'undefined' ? undefined : window.localStorage } catch { return undefined }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function readPlan(value: unknown): BehaviorPlan {
  const plan = isObject(value) ? value : {}
  const text = (key: keyof BehaviorPlan) => typeof plan[key] === 'string' ? plan[key] as string : ''
  return {
    horizon: text('horizon'), enoughLine: text('enoughLine'), minimumBoundary: text('minimumBoundary'),
    protectedValues: text('protectedValues'), ownGame: text('ownGame'), pressureSignals: text('pressureSignals'),
    pressureResponse: text('pressureResponse'), cooldownRule: text('cooldownRule'),
  }
}

function readReview(value: unknown): BehaviorReviewRecord | null {
  if (!isObject(value)) return null
  const { id, period, date, title, notes, checks, createdAt, updatedAt } = value
  if (typeof id !== 'string' || !['monthly', 'annual', 'decision'].includes(String(period)) ||
      typeof date !== 'string' || typeof title !== 'string' || typeof notes !== 'string' ||
      !Array.isArray(checks) || !checks.every(check => typeof check === 'string') ||
      typeof createdAt !== 'number' || !Number.isFinite(createdAt) ||
      typeof updatedAt !== 'number' || !Number.isFinite(updatedAt)) return null
  return { id, period: period as ReviewPeriod, date, title, notes, checks, createdAt, updatedAt }
}

export function loadBehaviorReview(storage: StorageLike | undefined = browserStorage()): BehaviorReviewState {
  if (!storage) return emptyBehaviorReviewState()
  try {
    const raw = storage.getItem(BEHAVIOR_REVIEW_STORAGE_KEY)
    if (!raw) return emptyBehaviorReviewState()
    const parsed: unknown = JSON.parse(raw)
    if (!isObject(parsed) || parsed.version !== 1) return emptyBehaviorReviewState()
    return {
      version: 1,
      plan: readPlan(parsed.plan),
      reviews: Array.isArray(parsed.reviews) ? parsed.reviews.map(readReview).filter((review): review is BehaviorReviewRecord => review !== null) : [],
    }
  } catch {
    return emptyBehaviorReviewState()
  }
}

export function saveBehaviorReview(state: BehaviorReviewState, storage: StorageLike | undefined = browserStorage()): boolean {
  if (!storage) return false
  try {
    storage.setItem(BEHAVIOR_REVIEW_STORAGE_KEY, JSON.stringify(state))
    return true
  } catch {
    return false
  }
}
