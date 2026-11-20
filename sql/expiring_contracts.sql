-- Recompete leads: market awards whose period of performance current end date
-- falls inside [expire_lo, expire_hi], ranked by total award value.
-- Only the snapshot built for this report week is read (snapshot_week): each
-- week's backfill stored its own lookback-window scan, so an older week's
-- report can't be polluted by a newer snapshot.
SELECT
    award_id,
    recipient,
    awarding_agency,
    awarding_sub_agency,
    contract_award_type,
    naics,
    end_date,
    award_amount,
    generated_internal_id
FROM awards
WHERE snapshot_week = $week
  AND end_date BETWEEN $expire_lo AND $expire_hi
  AND ($has_inc = 0 OR awarding_agency IN (SELECT unnest($inc)))
  AND (awarding_agency IS NULL OR awarding_agency NOT IN (SELECT unnest($exc)))
ORDER BY award_amount DESC, generated_internal_id
