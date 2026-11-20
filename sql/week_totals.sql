-- Weekly totals over the trend window: actions, net obligations, new-award
-- count. One row per week present in the database. Weeks with zero actions
-- are filled in by the caller against the full trend calendar, so a quiet
-- week still appears (and can be flagged "still being reported").
-- Agency include/exclude config applies to every aggregate, including this one.
SELECT
    week_label,
    week_end,
    count(*) AS actions,
    count(*) FILTER (is_new_award) AS new_awards,
    sum(amount) AS amount
FROM transactions
WHERE action_date BETWEEN $trend_start AND $week_end
  AND ($has_inc = 0 OR awarding_agency IN (SELECT unnest($inc)))
  AND (awarding_agency IS NULL OR awarding_agency NOT IN (SELECT unnest($exc)))
GROUP BY week_label, week_end
ORDER BY week_end
