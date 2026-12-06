-- Live Experiments consumes the retained game outcome directly. Runtime
-- writes no longer enqueue work for the archived paper-report pipeline.
CREATE FUNCTION public.paper_result_skip_runtime_input() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RETURN NULL;
END;
$$;

CREATE TRIGGER paper_result_skip_runtime_input
    BEFORE INSERT ON public.paper_result_input
    FOR EACH ROW WHEN (current_user IN ('predict_web', 'predict_collector')
        OR current_setting('predict.live_workspace', true) = 'on')
    EXECUTE FUNCTION public.paper_result_skip_runtime_input();
