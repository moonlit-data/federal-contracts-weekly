-- New contract actions in the report week (all transactions), plus a flag for
-- base awards (mod '0'). Sorted by amount desc, then a stable tie-break so the
-- same data always produces the same order.
-- Agency include/exclude config applies to every aggregate, including this one.
SELECT
    award_id,
    recipient,
    recipient_uei,
    awarding_agency,
    awarding_sub_agency,
    funding_agency,
    naics,
    award_type,
    parent_piid,
    action_date,
    action_type,
    mod,
    is_new_award,
    description,
    amount
FROM transactions
WHERE week_label = $week
  AND ($has_inc = 0 OR awarding_agency IN (SELECT unnest($inc)))
  AND (awarding_agency IS NULL OR awarding_agency NOT IN (SELECT unnest($exc)))
ORDER BY amount DESC, internal_id
