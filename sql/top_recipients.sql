-- Top recipients in the market over the trailing trend window, by net
-- obligations. Grouped by Recipient UEI - the stable entity id - not by
-- name, so same-name entities never merge and a rename can't split one
-- recipient's total. The display name is the most recent name seen for
-- that UEI. Rows without a UEI aggregate under NULL and are labelled
-- "(no recipient UEI)" by the caller rather than ranked as a company.
-- Ties break on UEI so output is deterministic.
SELECT
    recipient_uei,
    arg_max(recipient, action_date) AS recipient,
    count(*) AS actions,
    sum(amount) AS amount
FROM transactions
WHERE action_date BETWEEN $trend_start AND $week_end
  AND ($has_inc = 0 OR awarding_agency IN (SELECT unnest($inc)))
  AND (awarding_agency IS NULL OR awarding_agency NOT IN (SELECT unnest($exc)))
GROUP BY recipient_uei
ORDER BY amount DESC, recipient_uei
LIMIT $top_n
