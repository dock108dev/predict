ALTER TABLE public.data_runtime_command ADD COLUMN started_at timestamptz;

CREATE INDEX market_pull_receipt_received_at ON public.market_pull_receipt (received_at DESC);
