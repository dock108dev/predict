-- A newer provider timestamp can confirm the same material price. Preserve
-- the first source clock of that price without rewriting historical facts.
ALTER TABLE public.sgo_quote_revision ADD COLUMN price_source_order numeric;
