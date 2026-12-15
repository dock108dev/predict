CREATE TABLE public.execution_configuration (
    id text PRIMARY KEY,
    campaign_id text NOT NULL REFERENCES public.paper_campaign(id),
    version integer NOT NULL CHECK (version > 0),
    state text NOT NULL DEFAULT 'disarmed' CHECK (state = 'disarmed'),
    approval_mode text NOT NULL DEFAULT 'approve_each_order' CHECK (approval_mode = 'approve_each_order'),
    target_connection text NOT NULL DEFAULT 'novig_live' CHECK (target_connection = 'novig_live'),
    strategy jsonb NOT NULL,
    risk jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (campaign_id, version)
);
CREATE TRIGGER execution_configuration_immutable
    BEFORE UPDATE OR DELETE ON public.execution_configuration
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();

CREATE TABLE public.execution_control (
    configuration_id text NOT NULL REFERENCES public.execution_configuration(id),
    environment text NOT NULL CHECK (environment IN ('mock', 'novig_paper')),
    stopped boolean NOT NULL DEFAULT false,
    PRIMARY KEY (configuration_id, environment)
);
CREATE TABLE public.execution_order_intent (
    id uuid PRIMARY KEY,
    configuration_id text NOT NULL REFERENCES public.execution_configuration(id),
    environment text NOT NULL CHECK (environment IN ('mock', 'novig_paper')),
    market_id uuid NOT NULL,
    outcome_id uuid NOT NULL,
    connection_id uuid NOT NULL,
    limit_price numeric NOT NULL CHECK (limit_price > 0 AND limit_price < 1),
    native_quantity integer NOT NULL CHECK (native_quantity > 0),
    expires_at timestamptz NOT NULL,
    estimated_fee numeric NOT NULL CHECK (estimated_fee >= 0),
    maximum_cash numeric NOT NULL CHECK (maximum_cash >= limit_price * native_quantity * 0.01 + estimated_fee),
    evidence_reference jsonb NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN
        ('queued', 'open', 'partially_filled', 'filled', 'canceled', 'rejected', 'needs_reconciliation')),
    created_at timestamptz NOT NULL,
    dispatched_at timestamptz,
    venue_order_id uuid,
    filled_quantity integer NOT NULL DEFAULT 0 CHECK (filled_quantity BETWEEN 0 AND native_quantity),
    actual_cost numeric NOT NULL DEFAULT 0 CHECK (actual_cost >= 0),
    actual_fee numeric NOT NULL DEFAULT 0 CHECK (actual_fee >= 0),
    UNIQUE (environment, connection_id, venue_order_id),
    FOREIGN KEY (configuration_id, environment) REFERENCES public.execution_control
);
CREATE INDEX execution_intent_configuration ON public.execution_order_intent(configuration_id, environment);
CREATE TABLE public.execution_order_event (
    intent_id uuid NOT NULL REFERENCES public.execution_order_intent(id),
    event_key text NOT NULL,
    kind text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    venue_order_id uuid,
    venue_fill_id uuid,
    evidence jsonb NOT NULL,
    PRIMARY KEY (intent_id, event_key),
    UNIQUE (intent_id, venue_fill_id)
);
CREATE TRIGGER execution_order_event_immutable
    BEFORE UPDATE OR DELETE ON public.execution_order_event
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();
