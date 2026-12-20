-- A paid page changes many selections per game. Enqueue each game once
-- per statement, still under pregame_enqueue's transaction fence. Transition
-- tables exclude rejected conflicts and contain only the actual writes.
CREATE FUNCTION pregame_quote_events() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE game text;
BEGIN
    IF TG_OP='DELETE' THEN
        FOR game IN SELECT DISTINCT event_id FROM prior_quotes WHERE event_id<>'' ORDER BY 1 LOOP
            PERFORM pregame_enqueue('sportsgameodds',game);
        END LOOP;
    ELSIF TG_OP='INSERT' THEN
        FOR game IN SELECT DISTINCT event_id FROM next_quotes WHERE event_id<>'' ORDER BY 1 LOOP
            PERFORM pregame_enqueue('sportsgameodds',game);
        END LOOP;
    ELSE
        -- Clock-only confirmation remains silent. A changed revision has
        -- no prior image under the same immutable key and always qualifies.
        FOR game IN
            SELECT DISTINCT n.event_id FROM next_quotes n
            LEFT JOIN prior_quotes p USING(id,revision)
            WHERE n.event_id<>'' AND (p.id IS NULL OR n.is_current<>p.is_current
                OR n.facts IS DISTINCT FROM p.facts)
            ORDER BY 1
        LOOP
            PERFORM pregame_enqueue('sportsgameodds',game);
        END LOOP;
    END IF;
    RETURN NULL;
END $$;

DROP TRIGGER pregame_reference ON sgo_quote_revision;
CREATE TRIGGER pregame_reference_insert AFTER INSERT ON sgo_quote_revision
    REFERENCING NEW TABLE AS next_quotes FOR EACH STATEMENT EXECUTE FUNCTION pregame_quote_events();
CREATE TRIGGER pregame_reference_update AFTER UPDATE ON sgo_quote_revision
    REFERENCING OLD TABLE AS prior_quotes NEW TABLE AS next_quotes
    FOR EACH STATEMENT EXECUTE FUNCTION pregame_quote_events();
CREATE TRIGGER pregame_reference_delete AFTER DELETE ON sgo_quote_revision
    REFERENCING OLD TABLE AS prior_quotes FOR EACH STATEMENT EXECUTE FUNCTION pregame_quote_events();
