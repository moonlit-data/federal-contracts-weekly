-- Weekly obligations by awarding agency over the trailing trend window.
-- Net obligations (de-obligations count negatively, matching USAspending).
SELECT
    week_label,
    week_end,
    awarding_agency,
    count(*) AS actions,
    sum(amount) AS amount
FROM transactions
WHERE action_date BETWEEN $trend_start AND $week_end
  AND ($has_inc = 0 OR awarding_agency IN (SELECT unnest($inc)))
  AND (awarding_agency IS NULL OR awarding_agency NOT IN (SELECT unnest($exc)))
GROUP BY week_label, week_end, awarding_agency
ORDER BY week_end, amount DESC, awarding_agency
