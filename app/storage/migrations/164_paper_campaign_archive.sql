-- Retirement ends collection. Archiving is a separate, explicit operator action.
-- Keep the original campaigns available to execution controls and reconciliation.
CREATE TABLE public.paper_campaign_archive (
    campaign_id text PRIMARY KEY REFERENCES public.paper_campaign_retirement(campaign_id),
    archived_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE FUNCTION public.paper_campaign_archive_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    family text[];
BEGIN
    -- Serialize with signed Paper dispatch, activation and prospective registration.
    IF NOT pg_try_advisory_xact_lock(hashtextextended('novig-paper-automation', 0))
       OR NOT pg_try_advisory_xact_lock(hashtextextended('execution-paper-calendar', 0)) THEN
        RAISE EXCEPTION 'paper_campaign_automation_busy';
    END IF;
    LOCK TABLE public.paper_campaign IN SHARE MODE NOWAIT;
    IF NOT EXISTS (SELECT 1 FROM public.paper_campaign
                   WHERE id=NEW.campaign_id AND payload->>'parent_experiment_id' IS NULL) THEN
        RAISE EXCEPTION 'paper_campaign_archive_parent_required';
    END IF;
    SELECT array_agg(id) INTO family FROM public.paper_campaign
        WHERE id=NEW.campaign_id OR payload->>'parent_experiment_id'=NEW.campaign_id;
    -- Supersession hides a predecessor without giving it a cutoff. Removing
    -- a link in that chain could make a closed study look active again.
    IF EXISTS (SELECT 1 FROM public.paper_campaign
               WHERE (id=ANY(family) AND payload->>'supersedes' IS NOT NULL)
                  OR payload->>'supersedes'=ANY(family))
       OR EXISTS (SELECT 1 FROM public.paper_campaign_day WHERE campaign_id=ANY(family)) THEN
        RAISE EXCEPTION 'paper_campaign_archive_linked_history';
    END IF;
    -- A prior activation can have no explicit Stop timestamp. The immutable
    -- family cutoff also ends its authority, as in novig_paper_automation._cutoff.
    IF NEW.archived_at>clock_timestamp() OR EXISTS (
        SELECT 1 FROM unnest(family) AS member(id)
        LEFT JOIN public.paper_campaign_retirement r ON r.campaign_id=member.id
        WHERE r.cutoff_at IS NULL OR r.cutoff_at>NEW.archived_at
    ) THEN
        RAISE EXCEPTION 'paper_campaign_archive_requires_retirement';
    END IF;
    -- Retirement cannot settle an order or finish a queued candidate search.
    IF EXISTS (
        SELECT 1 FROM public.execution_order_intent i
        JOIN public.execution_configuration c ON c.id=i.configuration_id
        WHERE c.campaign_id=ANY(family) AND i.environment='novig_paper'
          AND i.state NOT IN ('filled','rejected','canceled')
    ) OR EXISTS (
        SELECT 1 FROM public.novig_paper_work w
        JOIN public.paper_campaign c ON c.id=w.campaign_id
        LEFT JOIN public.execution_order_intent i ON i.id=w.intent_id
        LEFT JOIN public.execution_order_event e ON e.intent_id=i.id AND e.event_key='venue_submission_response'
        WHERE w.campaign_id=ANY(family) AND w.skip_reason IS NULL
          AND (i.id IS NULL OR (i.state='rejected' AND c.payload->>'candidate_policy'='recheck_above_floor_1'
               AND (i.dispatched_at IS NULL OR e.evidence->'unsent'='true'::jsonb)))
    ) THEN
        RAISE EXCEPTION 'paper_campaign_automation_pending';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER paper_campaign_archive_guard BEFORE INSERT ON public.paper_campaign_archive
    FOR EACH ROW EXECUTE FUNCTION public.paper_campaign_archive_guard();
CREATE TRIGGER paper_campaign_archive_immutable BEFORE UPDATE OR DELETE ON public.paper_campaign_archive
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();

CREATE VIEW public.visible_paper_campaign AS
    SELECT c.* FROM public.paper_campaign c
    WHERE NOT EXISTS (SELECT 1 FROM public.paper_campaign_archive a
        WHERE a.campaign_id=COALESCE(c.payload->>'parent_experiment_id',c.id));

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_web') THEN
        GRANT SELECT ON public.paper_campaign_archive, public.visible_paper_campaign TO predict_web;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_collector') THEN
        GRANT SELECT ON public.paper_campaign_archive, public.visible_paper_campaign TO predict_collector;
    END IF;
END;
$$;
