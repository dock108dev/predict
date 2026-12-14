# Experiment analysis validation

## Before change

At the December 14 baseline, 49 existing paper methods, experiment API and grading tests passed. The signed-in campaign ledger projected committed decisions and exact matching grades. The application had no unified quantitative interpretation beyond the saved ledger outputs.

## Numerical and integration evidence

| Check | Observed result |
| --- | --- |
| Portable paper and analytics suite | 63 passed. Cases cover paired denominators, historical missing probabilities, exact quantile ties, simultaneous settlement, different stakes, pushes, voids, retained coverage, calibration, reproducible simulation, posterior direction and symmetry, comparison overlap, export and read-only API shape. |
| Disposable PostgreSQL 16 original decision and settlement paths | Two passed. A retained pending ticket became a $10 settled loss with a matched expectation. When the same event acquired an accepted corrected score, its old grade dropped from both the original ledger and analytics. The replacement win became $25 only after grading. The Dashboard-originated ticket fixture still sized, published and graded through its existing path. |
| Hosted read-only input reconciliation | The local engine independently reproduced the ledger’s paired paper P&L, expected P&L and exact committed stake from a consistent snapshot. All five checked model outputs were available. Private numerical evidence is retained with the owner review package. |
| Hosted participation projection | Observed verified passes, incomplete evaluations, exclusions and positive screening evidence all occurred. The retained decisions could not establish complete eligibility or executable quote coverage. |
| Hosted market behavior evidence | The checked exact-market records supplied entry liquidity. The late-price and reference-agreement estimates returned unavailable because the matching retained inputs were absent. |
| Timing | The tested 47-ticket cold analytic model calculation took about 78 ms locally. This measurement excluded HTTP, PostgreSQL and hosted network transport. It is a measured case rather than a service-wide latency target. |

Artifact locations under `test-results/` are ignored. The PostgreSQL JUnit output is `experiment-analytics-final-sql/junit.xml`. The genuine projection and generated results are private and remain outside version control. A regrade or new decision may legitimately change the next population digest and totals.

## Independent findings addressed

- Exact binary enumeration originally used floating-point transition probabilities, which moved a mathematically exact 2.5% lower tail boundary from −$22 to −$2. The exact path now accumulates rational masses and uses rational percentile thresholds.
- Settlement timestamps could tie. A path across sorted row identifiers introduced a drawdown between economically simultaneous results. Now cumulative values and drawdown use atomic timestamp groups.
- Older coverage counted stored `pass` dispositions after a closed window as verified no-trades. The shared reader now requires adjudicable market evidence for verified passes and retains separate closed-but-unevaluated and excluded counts.
- The posterior's probability of a positive ROI originally depended on the location of the break-even threshold within the integration grid. The current grid includes the threshold explicitly, and the tail integrates the corresponding trapezoid cells.

These corrections have targeted regression coverage. Independent quantitative re-review of the integrated result is tracked separately in the redesign review register. The local calculations and hosted source-participation read do not establish hosted deployment of the analytics API or the future economic performance of the experiment.
