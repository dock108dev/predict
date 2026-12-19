"""Team spellings and typed identifiers adjudicated against retained pregame evidence."""

from .names import name_key

VERSION = "pregame-team-review-20261218-slate"
SEASON = (2026, 2027)
# The SGO IDs are from the structured home/away frame. Novig subject IDs
# have both a native home-handicap witness and an exact linked SGO spread.
REVIEWS = (
    ("NCAAF", "NCAAF:NCAA140", "CINCINNATI_NCAAF", "9df623e6-e13d-479a-8f78-7d34433fc721",
     ("CIN", "Cincinnati", "Cincinnati Bearcats"), "1XWtSb9uoALdAIYB0bWe"),
    ("NCAAF", "NCAAF:ALA", "ALABAMA_NCAAF", "1bec1192-05d5-4328-a2c0-ce7ca3a99d7b",
     ("ALA", "Alabama", "Alabama Crimson Tide"), "1XWtSb9uoALdAIYB0bWe"),
    ("NCAAB", "NCAAB:M:D1:NCAA156", "COLORADO_STATE_NCAAB", "8612d385-f3f7-4359-9c2e-eb411770e5d7",
     ("CSU", "Colorado State", "Colorado State Rams"), "egSmJ7pt4Ymg0zFOCQge"),
    ("NCAAB", "NCAAB:M:D1:NCAA371", "LOYOLA_CHICAGO_NCAAB", "9820fe3d-7a39-49a0-8ee7-557785dc380f",
     ("Loyola Chicago", "Loyola (IL)", "Loyola Chicago Ramblers"), "R31HbcFWRx4ZwSpZ7C40"),
    ("NCAAB", "NCAAB:M:D1:NCAA229", "FLORIDA_ATLANTIC_NCAAB", "b2cef87d-d65d-4445-aa23-072b110dfd63",
     ("FAU", "Florida Atlantic", "Florida Atlantic Owls"), "R31HbcFWRx4ZwSpZ7C40"),
    ("NCAAB", "NCAAB:M:D1:NCAA466", "NEVADA_NCAAB", "6a9220ad-a673-452f-a9dc-d60894e45ecc",
     ("NEV", "Nevada", "Nevada Wolf Pack"), "egSmJ7pt4Ymg0zFOCQge"),
    ("NCAAB", "NCAAB:M:D1:NCAA441", "MONTANA_NCAAB", "0192afed-6961-441c-a07d-a8f5168d652a",
     ("MONT", "Montana", "Montana Grizzlies"), "cbcWNJ9WQzRRi17NpOFV"),
    ("NCAAB", "NCAAB:M:D1:NCAA408", "MERCYHURST_LAKERS_NCAAB", "c60e7f23-af93-4fe3-a7b4-8305b0905e93",
     ("Mercyh", "Mercyhurst", "Mercyhurst Lakers"), "EZRQzzuUQc3Izr67W4zo"),
    ("NCAAB", "NCAAB:M:D1:NCAA416", "MICHIGAN_STATE_NCAAB", "c0949909-8a30-4edc-88a6-3de58703ce34",
     ("Michigan St.", "Michigan State", "Michigan State Spartans"), "3QuYwrBosGBDCnyu8Aqo"),
    ("NCAAB", "NCAAB:M:D1:NCAA249", "GEORGE_WASHINGTON_NCAAB", "4b5e4333-968a-4012-b942-8af2f0a48cdf",
     ("George Washington", "George Washington Revolutionaries"), "slfq0mFPSeF9CK5BeQ5c"),
)


def team_review(venue, league, day, label, typed_id):
    """Return independent label and ID candidates for this provider and season."""
    if venue not in ("sportsgameodds", "novig") or day.year - (day.month < 8) != SEASON[0]:
        return set(), set(), []
    key = name_key(label) if label else None
    named, typed, sources = set(), set(), []
    for competition, canonical, sgo, novig, labels, evidence in REVIEWS:
        if competition != league:
            continue
        by_id = typed_id == (sgo if venue == "sportsgameodds" else novig)
        by_label = key != "csu" and key in tuple(map(name_key, labels))
        if by_id:
            typed.add(canonical)
        if by_label:
            named.add(canonical)
        if by_id or by_label:
            sources.append(evidence)
    return named, typed, sources


def team_aliases(league, day, canonical):
    if day.year - (day.month < 8) != SEASON[0]:
        return ()
    for competition, participant, _, _, labels, _ in REVIEWS:
        if (league, canonical) == (competition, participant):
            return labels
    return ()
