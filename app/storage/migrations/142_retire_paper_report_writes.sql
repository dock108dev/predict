-- The installed workspace keeps SELECT access to saved reports, jobs, and
-- evidence. Existing restricted roles no longer author or schedule replays.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'predict_web') THEN
        REVOKE INSERT, UPDATE ON public.paper_campaign_day, public.paper_result_job,
            public.paper_result_dependency, public.paper_result_report,
            public.research_workspace_definition, public.research_workspace_finding,
            public.research_workspace_run FROM predict_web;
        -- Runtime notification triggers still execute INSERT, which migration
        -- 139 makes a no-op. They never update the historical outbox.
        REVOKE UPDATE ON public.paper_result_input FROM predict_web;
    END IF;
END;
$$;
