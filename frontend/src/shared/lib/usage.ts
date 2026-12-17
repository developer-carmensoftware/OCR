import type { UsageData } from '@/shared/api/auth'

export type UsageStats = UsageData['usage'] & {
  /** Documents still available across both pools. */
  remaining: number
  isLow: boolean
}

/**
 * Fold the tenant's pools into the header badge stats. `remaining` is the whole
 * available pool — the same one `consume_document` charges (subscription window
 * → credits) — so a purchase is reflected immediately.
 *
 * `isLow` is the only threshold signal: credit-consumed counts are not in /usage, so a
 * used-percentage could only be approximated.
 */
export function computeUsageStats(usage: UsageData['usage'] | null): UsageStats | null {
  if (!usage) return null
  const { credit_balance, subscription } = usage
  const remaining = (subscription?.docs_remaining ?? 0) + credit_balance
  return {
    credit_balance,
    subscription,
    remaining,
    isLow: remaining <= 5,
  }
}
