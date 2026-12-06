# Retained Odds API tools

Predict uses SportsGameOdds for current sportsbook collection. The historical
Odds API scheduler, request manifests and captured transport checks live here for
checkout-only fixtures. The installed app reads the sealed accounting history
through `RetainedQuotaLedger` and keeps the old provider identity and Novig pause
mapping. The collection and accounting recovery controls return `provider_retired`.

From the repository root, `python -m offline.odds_api.odds_acquire --import-retained`
imports the existing NFL first-half response and its receipt. The source files
must already be present. Capture tests inject a mock transport or use a loopback
fixture. Source readers and importers preserve provider identities, original
prices and observations in the retained evidence.
