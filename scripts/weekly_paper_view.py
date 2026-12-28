"""Accessible static HTML for a saved weekly paper analysis. No external assets."""

from fractions import Fraction as F
from html import escape
from math import ceil, floor
from app.comparison import main_first
from app.comparison.pregame_valuation import decimal_display
from app.research.verified_report import american_price
from app.storage.store import stamp

HEAD = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Predict · Weekly paper results</title>
<style>
*{box-sizing:border-box}
body{background:#f4f7fa;color:#183048;font:16px/1.5 system-ui,sans-serif;font-variant-numeric:tabular-nums;margin:0}
main{max-width:1296px;margin:auto;padding:clamp(12px,4vw,48px)}
section{background:white;border:1px solid #d5e0e8;margin-block:24px;border-radius:10px;padding:clamp(12px,2.4vw,24px)}
h1,h2,h3{margin:0 0 12px;line-height:1.25;letter-spacing:-.02em}h1{font-size:clamp(26px,4.4vw,42px)}
header{font-weight:700;color:#29587d;letter-spacing:.09em;font-size:13px;margin-bottom:12px}
a,summary{color:#175789;font-weight:600}summary{cursor:pointer;padding:8px 0}
:focus-visible{outline:3px solid #226898;outline-offset:2px}
p{max-width:86ch}small{display:block;font-size:14px;color:#445d70}
div{overflow-x:auto;margin:12px 0}table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:14px}
th,td{text-align:right;border-bottom:1px solid #e1e9ef;padding:8px 6px}
tr>*:first-child{text-align:left}tbody th{background:#fff}thead th{background:#edf3f7}
svg{display:block;width:100%;height:auto;max-height:385px}text{fill:#385674;font-size:18px}
b{color:#145992}.actual{color:#007054}nav a{display:inline-block;margin:0 15px 6px 0}
dl>div{margin:0;overflow:visible;overflow-wrap:anywhere}dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:12px}
dt{font-size:14px;color:#40566b}dd{margin:0;font-weight:650;font-size:23px}
@media(min-width:680px){tr>*:first-child{position:sticky;left:0}}
@media(max-width:560px){text{font-size:25px}table{font-size:13px}}
@media print{body{background:white}main,section{padding:0}section{border:none}table{font-size:9px}td,th{padding:3px}}
</style><main><header>PREDICT &nbsp; / &nbsp; PAPER ONLY</header><h1>Weekly paper results</h1>"""


def number(x, places=4):
    return "—" if x is None else decimal_display(F(x), places)


def pct(x):
    return "—" if x is None else number(100 * F(x), 3) + "%"


def table(label, head, rows):
    cols = "".join(f'<th scope="col">{escape(k)}</th>' for k in head)
    body = ""
    for row in rows:
        key, *values = row
        cells = "".join(
            f"<td>{escape(str(v if v is not None else '—'))}</td>" for v in values
        )
        body += f'<tr><th scope="row">{escape(str(key))}</th>{cells}</tr>'
    return f'<div role="region" tabindex="0" aria-label="{escape(label)}"><table><thead><tr>{cols}</tr></thead><tbody>{body}</tbody></table></div>'


def summary(label, groups):
    return table(
        label,
        [
            label,
            "Fills",
            "Compared",
            "Games",
            "Stake $",
            "Expected $",
            "Actual $",
            "Expected ROI",
            "Actual ROI",
            "Expected wins",
            "Wins",
            "Mean forecast",
            "Win rate",
        ],
        [
            [
                name,
                r["fills"],
                r["matched"],
                r["games"],
                number(r["stake"]),
                number(r["expected"], 6),
                number(r["actual"]),
                pct(r["expected_roi"]),
                pct(r["actual_roi"]),
                number(r["expected_wins"], 3),
                r["wins"],
                pct(r["mean_probability"]),
                pct(r["win_rate"]),
            ]
            for name, r in groups
        ],
    )


def chart(trades):
    rows = [r for r in trades if r["actual"] is not None]
    if not rows:
        return "<p>No matching wins or losses yet. Closed positions without a decisive score remain separate.</p>"
    actual = [0] + [r["cumulative_actual"] for r in rows]
    expected = [0] + [r["cumulative_expected"] for r in rows]
    low, high = floor(min(*actual, *expected)), ceil(max(*actual, *expected))

    def xy(i, v):
        return (
            f"{104 + 600 * i / len(rows):.2f}",
            f"{256 - 230 * float((v - low) / (high - low)):.2f}",
        )

    parts = [
        '<p><b>Expected · dashed</b> &nbsp; <b class="actual">Actual · solid</b></p>',
        '<svg viewBox="0 0 746 305" role="img" aria-label="Cumulative simulated profit by number of decisive fills in purchase order. Values follow.">',
    ]
    for i in range(5):
        value = low + (high - low) * F(i, 4)
        _, y = xy(0, value)
        parts.append(
            f'<path d="M104 {y}H704" stroke="#cedbe6"/><text x="94" y="{y}" dy="6" text-anchor="end">${number(value, 2)}</text>'
        )
    for i in sorted({round(j * len(rows) / 4) for j in range(5)}):
        x, _ = xy(i, 0)
        parts.append(f'<text x="{x}" y="286" text-anchor="middle">{i}</text>')
    for points, color, dash in (
        (actual, "#007054", "none"),
        (expected, "#145992", "10 6"),
    ):
        path = " ".join(",".join(xy(i, v)) for i, v in enumerate(points))
        parts.append(
            f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="4" stroke-dasharray="{dash}"/>'
        )
    parts.append(
        "</svg><small>Number of wins and losses in purchase order · USD, including modeled fees.</small>"
    )
    return "".join(parts)


def selection(r):
    line = r["line"]
    if not line:
        return f"{r['selection_label']} ML"
    return (
        r["selection_label"]
        + " "
        + decimal_display(F(line), 1, signed=r["family"] == "spread")
    )


def trades_table(rows):
    return table(
        "Fill details",
        [
            "Trade",
            "Day ET",
            "Game",
            "Pick",
            "Exchange",
            "Posted odds",
            "Average entry odds",
            "After-fee odds",
            "Contracts",
            "Fee $",
            "Stake $",
            "Hours to start",
            "Detection EV",
            "Verification EV",
            "Fill EV",
            "Fair odds at entry",
            "State",
            "Expected $ at entry",
            "Actual $",
        ],
        [
            [
                f"#{r['id']}",
                r["day"],
                r["game"],
                selection(r),
                r["venue"],
                american_price(r.get("execution_best_price")),
                american_price(r["price"]),
                american_price(F(r["stake"]) / F(r["execution_modeled_native_quantity"]))
                if r["stake"] is not None else None,
                r["execution_modeled_native_quantity"],
                r["execution_modeled_fee_usd"],
                number(r["stake"]),
                number(r["hours"], 2),
                pct(r["original_modeled_net_ev"]),
                pct(r["checked_modeled_net_ev"]),
                pct(r["ev"]),
                american_price(r["probability"]),
                r["grade_state"],
                number(r["expected"], 6),
                number(r["actual"]),
            ]
            for r in rows
        ],
    )


def closing_section(data):
    closing = data.get("closing")
    if closing is None:
        return '<section id="close"><h2>Sportsbook close</h2><p>Closing evidence unavailable in this snapshot.</p></section>'

    n = closing["matched"]
    settled = closing["settled"]

    def share(key):
        return (
            f"{closing[key]} / {n} ({number(F(100 * closing[key], n), 2)}%)"
            if n
            else "Unavailable"
        )

    def dollars(value):
        return ("−" if F(value) < 0 else "") + "$" + number(abs(F(value)), 2)

    grade_text = (
        f"On {settled['n']} matched decisive grades, stake {dollars(settled['stake_usd'])}, "
        f"entry expectation {dollars(settled['entry_usd'])}, closing expectation {dollars(settled['close_usd'])}, "
        f"realized {dollars(settled['actual_usd'])}, realized ROI {number(settled['roi_pct'], 2)}%."
        if settled["n"]
        else "No matched wins or losses yet."
    )
    weight_text = (
        f"Weighted by {dollars(closing['stake_usd'])} in matched stake."
        if n
        else "Closing EV unavailable."
    )
    coverage_text = (
        f" ({number(closing['coverage_pct'], 2)}%)" if closing["elapsed"] else ""
    )

    metric_table = table(
        "Matched sportsbook comparisons",
        ["EV", "Entry %", "Close %", "Change pp"],
        [
            [
                "Mean",
                number(closing["entry_pct"], 2),
                number(closing["close_pct"], 2),
                number(closing["change_pp"], 2),
            ],
            [
                "Weighted",
                number(closing["weighted_entry_pct"], 2),
                number(closing["weighted_close_pct"], 2),
                number(closing["weighted_change_pp"], 2),
            ],
        ],
    )
    reasons = (
        ", ".join(
            f"{count} {key.replace('_', ' ')}"
            for key, count in closing["missing"].items()
        )
        or "none"
    )
    trades = closing["trades"]
    def fair_prices(values):
        return ", ".join(f"{book} {american_price(F(p) / 100)}" for book, p in values.items()) or None

    individual = table(
        "Closing evidence by purchase",
        [
            "Trade",
            "Game",
            "Status",
            "Entry EV %",
            "Closing EV %",
            "Change pp",
            "Selected book",
            "Fair odds at close",
            "Fair by book at entry",
            "Fair by book at close",
            "Oldest source (s)",
            "Books changed",
            "Grade",
            "P&L $",
        ],
        [
            [
                f"#{r['id']}",
                r["game"],
                t["status"].replace("_", " "),
                number(t["entry_pct"], 2),
                number(t["close_pct"], 2),
                number(t["change_pp"], 2),
                t.get("book"),
                american_price(t.get("probability_exact")),
                fair_prices(t.get("entry_books", {})),
                fair_prices(t.get("books", {})),
                number(t["age_seconds"], 1),
                {True: "Yes", False: "No", None: None}[t["books_changed"]],
                r["grade_state"],
                number(r["actual"]),
            ]
            for r in data["trades"]
            for t in [trades[r["id"]]]
        ],
    )
    categories = table(
        "Sportsbook closing groups",
        [
            "Group",
            "Segment",
            "Matched / elapsed",
            "Awaiting",
            "Entry %",
            "Close %",
            "Change pp",
            "Positive",
        ],
        [
            [
                key.replace("_", " "),
                label,
                f"{m['matched']} / {m['elapsed']}",
                m["awaiting"],
                number(m["entry_pct"], 2),
                number(m["close_pct"], 2),
                number(m["change_pp"], 2),
                f"{m['positive']} / {m['matched']}" if m["matched"] else None,
            ]
            for key, groups in closing["breakdowns"].items()
            for label, m in sorted(groups.items())
        ],
    )
    return (
        '<section id="close"><h2>Did the purchases beat the sportsbook close?</h2>'
        f"<p>{n} / {closing['elapsed']} elapsed purchases matched{coverage_text}. "
        f"{closing['awaiting']} awaiting kickoff out of {closing['total']} purchases. Missing by reason · {escape(reasons)}.</p>"
        f"{metric_table}<small>{weight_text} Changes use percentage points.</small>"
        f"<p>Positive {share('positive')} · Improved {share('improved')} · "
        f"At least 3% {share('threshold')} · Negative {share('negative')}.</p>"
        f"<p>{grade_text}</p>"
        "<p>Keep the original quantity, price and fees. Use the lowest fair probability from at least two complete same-book pairs on the exact line. "
        "The oldest qualifying source must be within 15 minutes of scheduled start. Clocks, original prices and contributors are in Exact values.</p>"
        f"<p>Matched games · {closing['games']}. Games with multiple purchases across the study · {len(closing['correlated_games'])}. "
        "Trades on the same game may be correlated. Missing lines may systematically exclude certain trades. Small samples cannot establish profitability.</p>"
        f"<small>Scroll across for prices, ages and grades. A dash means unavailable.</small>{individual}"
        "<details><summary>Closing coverage and movement by group</summary>"
        f"<small>Closing age and book count apply only to matched purchases.</small>{categories}</details></section>"
    )


def main_section(data):
    risk, decisions = data["exposure"], data["decisions"]
    out = [
        '<section id="decisions"><h2>Main-first decisions</h2>',
        f"<p>Active risk $ {number(risk['active_usd'])} · Peak simultaneous risk $ {number(risk['peak_usd'])} "
        f"at {escape(risk['peak_at'] or '—')}. Risk remains open until the current retained grade time. Corrections may revise this estimate.</p>",
    ]
    m = data.get("measurements")
    if m:
        # Older exports counted unsampled games as unknown. Use retained
        # window identities and comparisons, never today's working prices.
        sampled = [g for g in m["games"] if g.get("sampled_purchase",
                   g["attempts"] or {"main", "both"}.intersection(g.get("windows", {})))]
        peaks = [g["max_qualifying"] for g in sampled]
        versions = ", ".join(m.get("measurement_versions", ["legacy"])) or "No purchase windows"
        out.append(f"<p>{int(m['observed'])} games observed · {len(sampled)} sampled in a purchase window. "
                   f"Measurement definitions · {escape(versions)}. "
                   "Peaks with missing competitors are lower bounds. Earlier readings are separate.</p>")
        out.append(table("Sampled games", ["None observed", "One", "Multiple", "Unknown"],
                         [[peaks.count(0), peaks.count(1), sum((p or 0)>1 for p in peaks), peaks.count(None)]]))
        missed = sum(g["max_qualifying"] is not None and g["max_qualifying"] > 0 and not g["attempts"]
                     for g in m["games"])
        out.append(f"<p>{missed} of {int(m['one']) + int(m['multiple'])} games with qualifying samples had no comparison group. "
                   "Actual missed fills are unknown. Sampled windows and exclusions are in Exact values.</p>")
    else:
        out.append("<p>Sample coverage unavailable in this snapshot.</p>")
    comparisons = mixed = 0
    rows = []
    for d in decisions:
        choices = d.get("candidates", [])
        verified = [c for c in choices if not c.get("reason")]
        comparisons += len(verified) > 1
        mixed += len({c["role"] for c in verified}) > 1
        for c in choices or [{}]:
            selected = c.get("id") is not None and c["id"] == d.get("winner")
            rows.append([
                d["game"], d["cutoff"], c.get("observation_id"), c.get("venue"), c.get("family"),
                c.get("side"), number(c.get("line"), 2), c.get("role"), number(c.get("anchor"), 2),
                number(c.get("distance"), 2), c.get("effective_odds"), american_price(c.get("probability")),
                pct(c.get("ev")), number(c.get("risk")), number(c.get("expected"), 6),
                "Selected" if selected else c.get("reason") or ("Verified" if c else None),
                d["reason"].replace("_", " "), d["status"], d["outcome"],
                ", ".join(d.get("unchanged_failures", [])) or None,
            ])
    out.append(f"<p>{comparisons} of {len(decisions)} decisions had multiple verified contenders. "
               f"{mixed} included both mains and alternates. Selection and missing coverage limit comparisons.</p>")
    out.append("<p>Contender terms precede execution. A selected offer still needs a supported fill. Spread anchors use the home side.</p>")
    out.append(table("Contenders at selection", [
        "Game", "Cutoff", "Observation", "Exchange", "Market", "Side", "Line", "Role", "Main", "Distance",
        "After fees", "Fair", "Net EV", "Risk $", "Expected $", "Check", "Reason for choice", "Decision state",
        "Outcome reason", "Skipped unchanged failures",
    ], rows))
    return "".join(out) + "</section>"


def render(data):
    main = data.get("policy") == main_first.POLICY
    total, active, settled, states = (
        data["total"],
        data["active"],
        data["settled"],
        data["states"],
    )
    days = data["days"]
    rows = data["trades"]
    n = total["fills"]
    out = [
        HEAD,
        f"<small>Observation {escape(str(data['through'] or '—'))} · Report as of {stamp(data['as_of']).isoformat()}</small>",
        '<nav><a href="#close">Sportsbook close</a><a href="#purchases">Purchases</a><a href="#days">Days</a><a href="#groups">Breakdowns</a><a href="#risk">Sensitivity</a><a href="#coverage">Coverage</a><a href="report.json">Exact values</a></nav>',
        f"<section><h2>{total['matched']} of {n} purchases compared</h2>",
        f"<p>{settled['count']} settled · {states.get('win', 0)} wins · {states.get('loss', 0)} losses · {states.get('push', 0)} pushes · {states.get('void', 0)} voids. "
        f"{active['count']} active · {states.get('pending', 0)} pending · {states.get('unresolved', 0)} unresolved.</p>",
    ]
    metrics = [
        ("Graded stake $", number(total["stake"])),
        ("Expected profit $", number(total["expected"], 6)),
        ("Actual profit $", number(total["actual"])),
        ("Expected return", pct(total["expected_roi"])),
        ("Actual return", pct(total["actual_roi"])),
        ("Drawdown $", number(data["drawdown"])),
    ]
    out.append(
        "<dl>"
        + "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in metrics)
        + "</dl>"
    )
    out.append(
        f"<p>{total['games']} games compared. All expected and actual returns divide profit by stake on exactly the same wins and losses. Each win or loss uses its frozen net cashflow. Pushes and voids contribute to neither return.</p>"
    )
    out.append(
        summary(
            "Window",
            [
                ("Full study", total),
                (f"Last {min(7, len(days))} ET dates", data["last_week"]),
            ],
        )
    )
    if total["matched"]:
        out.append(
            f"<p>Forecast {number(total['expected_wins'], 3)} wins ({pct(total['mean_probability'])}). Observed {total['wins']} ({pct(total['win_rate'])}).</p>"
        )
    out.append(chart(rows))
    out.append(
        table(
            "Cumulative values",
            [
                "Trade",
                "Game",
                "Result",
                "Expected $",
                "Actual $",
                "Cumulative expected $",
                "Cumulative actual $",
                "Below peak $",
            ],
            [
                [
                    f"#{r['id']}",
                    r["game"],
                    r["grade_state"],
                    number(r["expected"], 6),
                    number(r["actual"]),
                    number(r["cumulative_expected"], 6),
                    number(r["cumulative_actual"]),
                    number(r["drawdown"]),
                ]
                for r in rows
                if r["actual"] is not None
            ],
        )
    )
    out.append(
        f"<small>Drawdown measures the largest simulated decline from a prior peak including zero. The chart uses purchase order and current grades. Ordering current results by observation time and grouping ties gives a drawdown of ${number(data['grade_drawdown'])}. Both measures are retrospective.</small></section>"
    )
    if main:
        out.append(main_section(data))
    out.append(closing_section(data))
    out.append(
        '<section id="purchases"><h2>Frozen purchases</h2><p>Entry uses the modeled average price. Each trade shows its own expectation, including active positions. Scroll across for the three EV observations and grades.</p>'
    )
    if active["count"]:
        out.append(
            f"<h3>Active · {active['count']}</h3><p>Stake ${number(active['staked_usd'])} · Expected ${number(active['expected_usd'], 6)} · Weighted EV {pct(active['expected_roi'])}.</p>"
        )
        out.append(
            trades_table(
                [r for r in rows if r["grade_state"] in ("pending", "unresolved")]
            )
        )
    out.append(f"<h3>Settled · {settled['count']}</h3>")
    out.append(
        trades_table(
            [r for r in rows if r["grade_state"] not in ("pending", "unresolved")]
        )
    )
    if data["changes"] is not None:
        out.append(
            f"<h3>New or changed since prior export · {len(data['changes'])}</h3>"
        )
        out.append(
            table(
                "Changes",
                ["Trade", "Previous", "Now", "Previous P&L $", "Current P&L $"],
                [
                    [
                        f"#{r['id']}",
                        r["before"],
                        r["after"],
                        number(r.get("prior", {}).get("grade_pnl_usd")),
                        number(r.get("current", {}).get("grade_pnl_usd")),
                    ]
                    for r in data["changes"]
                ],
            )
        )
        out.append(
            "<small>Changes include a new result record even if the grade is unchanged. Compare retained IDs in the exact values.</small>"
        )
    out.append('</section><section id="days"><h2>Operating days</h2>')
    out.append(
        f"<p>{n} fills over {len(days)} calendar dates in America/New_York · {number(F(n, len(days)), 2)} per date touched. Includes {sum(not d['fills'] for d in days)} zero-fill days and {sum(d['partial'] for d in days)} partial days. No extrapolation.</p>"
    )
    out.append(
        table(
            "Days",
            [
                "Fill day ET",
                "Window",
                "Seconds with a gap",
                "Detections",
                "Fills",
                "Compared",
                "Stake $",
                "Expected $",
                "Actual $",
            ],
            [
                [
                    d["day"],
                    ("Partial day" if d["partial"] else "Full day")
                    + (" · Gaps" if d["gap_seconds"] else ""),
                    number(d["gap_seconds"], 3),
                    d["observations"],
                    d["fills"],
                    d["matched"],
                    number(d["stake"]),
                    number(d["expected"], 6),
                    number(d["actual"]),
                ]
                for d in days
            ],
        )
    )
    out.append(
        "<small>Days use local midnight. Detections use detection time. Fills use completion time. Gap seconds count overlapping interruptions once across feeds, including partial outages.</small></section>"
    )
    out.append(
        '<section id="groups"><h2>Who and what was selected</h2><p>Fills include every purchase. Games and all other measures cover only decisive trades. Each dimension counts the same cohort again.</p>'
    )
    labels = [
        "Exchange",
        "Sport",
        "League",
        "Market",
        "Sportsbook pair at detection",
        "Policy line role" if main else "Dashboard line role",
        "After-fee odds" if main else "Entry price",
        "Time to start",
        "Exact fill EV",
        "Fair probability",
    ]
    for label, groups in zip(labels, data["breakdowns"].values(), strict=True):
        out.append(summary(label, groups.items()))
    if total["matched"]:
        out.append(
            f"<p>Brier score {number(total['brier'], 6)}. This is the mean squared probability error on decisive fills, with a win scored as 1 and a loss as 0. Lower values indicate smaller errors.</p>"
        )
    out.append(
        "<p>Expected wins sum the verified probabilities. Compare the mean forecast with the observed win rate within each probability band. They describe selected trades only. A handful of games or a thinly sampled exchange cannot establish calibration or a sustainable edge.</p></section>"
    )
    out.append('<section id="risk"><h2>Shared game risk</h2>')
    out.append(summary("Game", [(r["game"], r) for r in data["games"]]))
    out.append(
        "<p>Remove all decisive positions in one group at a time, starting with the largest absolute contribution to simulated profit. Related positions share risks. This sensitivity analysis gives no confidence level.</p>"
    )
    for label, k in (("game", "by_game"), ("day", "by_day")):
        if data[k]:
            out.append(
                summary(
                    "Without " + label, [(r["omit"], r["remaining"]) for r in data[k]]
                )
            )
        else:
            out.append(f"<p>Need two or more graded {label}s to leave one out.</p>")
    out.append('</section><section id="coverage"><h2>Opportunity coverage</h2>')
    c = data["coverage"]
    out.append(
        f"<p>{data['observations']} saved contenders. {c.get('No decision recorded', 0)} of {c.get('Decision cohorts', 0)} comparison groups have no decision recorded. Requests are counted per contender, including shared requests.</p>" if main else
        f"<p>{data['observations']} saved observations. Within this ledger, {c.get('Missing first attempt', 0)} eligible first selections lack an attempt record. Independent Dashboard coverage outside the ledger is unknown. An attempt can be recorded even when neither check could be sent. Request times describe checks per selection, including shared requests.</p>"
    )
    for k, title in (
        ("coverage", "Observations"),
        ("dispatch", "Recorded checks per contender" if main else "Recorded checks per first attempt"),
        ("dispositions", "Decision outcomes" if main else "First-attempt outcomes"),
    ):
        out.append(table(title, [title, "Count"], sorted(data[k].items())))
    out.append(
        "<p>Only enrolled contenders enter the decision ledger. A missing or interrupted check cannot establish whether an offer would have filled. Gaps outside recorded coverage are unknown.</p>" if main else
        "<p>The ledger records qualifying changes, including repeats and thin quotes. An unavailable check gives no evidence of a fill. Historical defects and changes in source coverage affect which selections reached execution. Detailed exchange comparisons require the matching verification history.</p>"
    )
    out.append(
        f"<details><summary>{len(data['gaps'])} recorded interruptions</summary>"
    )
    out.append(
        table(
            "Interruptions",
            ["Venue", "Reason", "Start", "End"],
            [
                [r["venue"], r["reason"], r["started_at"], r["ended_at"] or "Open"]
                for r in data["gaps"]
            ],
        )
    )
    out.append("</details></section></main></html>")
    return "".join(out)
