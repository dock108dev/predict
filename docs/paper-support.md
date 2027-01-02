# Paper Trading evidence in Admin → Support

Open **Admin → Support** or follow a Paper Trading evidence link. The status
comes from the same current owner read as [Paper Trading](paper-trading.md).
A saved record never determines today's status. Use **Admin → Preferences** for
the owner controls. From a filtered list, **Return to Paper Trading** retains
the list address. Browser Back also preserves the earlier history entry.

## Reading a decision

Start with the game, selected line and outcome. **Original** and
**Independent check** can show different sportsbooks. Each **Fair odds**
calculation uses the pair saved at that stage. A missing opposite side
stays missing. The observation timeline uses UTC and includes later grade
changes. Expand **Record identifiers** for exact IDs and the receipt digest.
**Trace original offer revision** opens the other attempts on that revision.

Follow **Inspect sportsbook receipt** or **Trace venue quote** to see the
request, response and downstream use. The trace can return to the same
Support record and its Paper Trading selection. For earlier campaigns,
**Capture log** opens the T−10 trail. Follow an offer revision into Quote
trace and use **Return to T−10 trail** to get back to that capture. The
navigation context is excluded from the receipt query and export.

## Find an exact record

- **Observation date (UTC)** finds offer revisions by observation time and
  earlier standalone checks by detection time. **Offer ID** finds retained
  matches across periods. Each result identifies its policy and timestamp.
  Choose a revision to inspect the original price, rules, local check,
  admission faults and individual comparison attempts.
- **Observation ID** opens one attempt, including independent checks,
  decision, simulated execution, applicable grade and retained correction
  history. Numeric trade IDs use the same observation identity. Open the
  related period for delivery evidence and replay exports.
- Exact campaign bookmarks still open the saved policy and decisions.
  Campaigns are absent from the lookup menu. A bookmark
  with a date keeps the original Eastern game day. Follow the capture log
  for the event, game, schedule and target time. Support can read an
  archived family by exact ID without restoring it to discovery. Signed
  Novig Paper evidence is separate from the simulated fills in Paper Trading.
- **Trade or ticket ID** accepts a retained ticket hash. If the same ticket
  belongs to several reports, supply the original report or campaign ID in
  the bookmark. For example, use
  `/admin?section=support&run=REPORT_ID&ticket=TICKET_ID` with the original
  IDs. A saved `result` and `variant` pin the grading version and portfolio.
  Missing, conflicting or unsupported selectors cannot select another version.
  On an exact campaign ticket, open **Result source and recorded occurrence**
  for the original kickoff, provider event and scheduled correction status.
  A retained receipt is available only when it matches that result.

Earlier `/experiments` and `/research` bookmarks with exact identifiers route
to these readers. Generic entry links go to Paper Trading. Creation,
revision, scheduling, comparison and conversion pages are retired.

## Diagnose a gap

Check **Admin → Preferences → Paper Trading** or the Support summary for
the active backlog, oldest due work, last committed consumption, completed
comparison and automatic continuation. A new period can be waiting for its
first publication. A 30-second delay, halted delivery or storage refusal
precludes Ready even with a fresh worker. Check affected venues and open
holds before interpreting a quiet interval.

The daily storage rate uses the oldest sample between an hour and seven
days ago. Ten-minute samples include retained delivery pages, SQL usage
and filesystem free space. A slower disk or SQL rate cannot hide faster
Paper growth. A warning appears below 30 projected days, below 10% of SQL
capacity in spare bytes (up to 8 GiB), or at 75% queue use. Check the
[allocation](main-storage.md#allocation-and-rollover), the latest verified
backup and peak staging space. A falling database or disk reading can reflect
vacuum or a completed transfer. Check again across ordinary maintenance.

1. Check the worker timestamp, collection state, source holds and open
   reservations. **Paper capacity** reports shared admission room. Delivery
   sits inside the decision pool. A forecast grants no permission to increase
   limits or release a hold.
2. Follow the daily coverage link for the same UTC range, or look up a
   period ID. Inspect missed deliveries, shared cursors and incidents. The
   incident list covers that period. A later comparable success at the same
   stage can establish recovery. Silence or a response alone cannot.
3. Follow **Inspect affected offers** and open an observation. Compare the
   request and save clocks with the saved prices and checks. Use **Quote
   trace** and **Credit reservations** for original receipts
   and unresolved charges. Keep unresolved work protected through recovery.

### Delivery evidence

A halt blocks new checks across both exchanges. The period shows the first
recorded failure in UTC. A stopped period retains its interruption even when
a later period is healthy. Stop ends coverage without proving recovery.
Expand each source and reason to see intervals that recovered, remained
open at the evidence cutoff or ended with a stopped period. The display
combines each delivery failure with its uncounted operational marker.
Exports preserve both records. A newer status read can supersede the
snapshot for current operations.

Published and consumed IDs identify committed positions within each lane.
Retained packet and timer counts describe outstanding evidence. Neither the
counts nor a difference between IDs measures missed offers.

A capture can fail before it receives a packet ID. A consumer failure can
roll back earlier packets and members in the same turn. Read the failed
stage, source, lane, packet, predecessor, zero-based member or timer origin
where available. New delivery capacity failures record requested bytes and
room after the reserve at refusal. A negative value means the reserve was
already encroached on. A later capacity read can differ after rollback or
queue progress. Older records may only identify a class. A missing field
cannot establish the failing input. The JSON and ZIP manifest retain the
original counter as `recorded_missed` for operational gaps. Unmeasured
losses appear as `missed: null`. Preserve the original files and use the
[owner recovery procedure](markets-experiment.md#a-period-with-a-recorded-delivery-halt).

**Export this selection** saves the displayed page as JSON. The digest covers
the selection and evidence except the read clock and digest itself. A changed
selection requires another read before download. **Export full period**
retains the original policy and replay identity for a single period, independent
of daily filters. Markets ZIP exports check the displayed period cutoff.
Earlier observation-only records have CSV exports. Historical reports retain
their original report and versioned grading exports. These reads use the
existing dashboard permission and never call a provider or submit a command.
