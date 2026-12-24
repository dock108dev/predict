-- Paid and working data have separate owners. Only optional exchange
-- diagnostics acquire a per-receipt deadline, and only on future inserts.
ALTER TABLE public.receipt_audit_native ADD COLUMN book_expires_at timestamptz;

-- The old time indexes repeated long IDs on every entry. A mix of 10-minute
-- stream and long-lived HTTP keys kept those pages allocated under churn.
-- Primary keys still enforce identity. The reader orders ties explicitly.
DROP INDEX public.receipt_audit_native_source;
DROP INDEX public.receipt_audit_native_arrival;
DROP INDEX public.receipt_audit_use_age;
DROP INDEX public.receipt_audit_item_game;
-- Each receipt is a new key. The GIN dictionary kept growing after the
-- links expired. Only an individual audit lookup filters this short window.
DROP INDEX public.receipt_audit_use_receipts;
CREATE INDEX receipt_audit_native_arrival ON public.receipt_audit_native(received_at);
CREATE INDEX receipt_audit_native_expiry ON public.receipt_audit_native(book_expires_at)
    WHERE book_expires_at IS NOT NULL;
CREATE INDEX receipt_audit_use_age ON public.receipt_audit_use(published_at);
CREATE INDEX receipt_audit_item_game ON public.receipt_audit_item(game_id) WHERE game_id IS NOT NULL;
