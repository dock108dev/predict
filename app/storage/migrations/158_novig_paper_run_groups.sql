DROP INDEX public.paper_campaign_novig_week_variant;

CREATE UNIQUE INDEX paper_campaign_novig_week_variant
    ON public.paper_campaign ((payload->>'activation_at'), (payload->>'variant'))
    WHERE payload->>'experiment_policy'='novig-final-ten-minutes-1';
