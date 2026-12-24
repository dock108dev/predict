-- Existing split-role installations can already have every table at 166
-- without the collector permissions added to the fresh-install role policy.
-- Give the release runner a pending upgrade. No receipt data changes here.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'predict_collector') THEN
        GRANT TRUNCATE ON TABLE public.receipt_audit_native,
            public.receipt_audit_item, public.receipt_audit_use TO predict_collector;
    END IF;
END $$;
