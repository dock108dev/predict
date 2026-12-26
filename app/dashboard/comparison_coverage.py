"""Explain the decision already made for an exchange side, without revaluing it."""

_REASONS = {
    "reference_update_rejected": "rejected",
    "reference_exact_pair_unavailable": "exact_pair",
    "reference_two_trusted_books_required": "trusted_books",
    "reference_stale": "expired",
    "reference_confirmation_unavailable": "unavailable",
    "reference_withdrawn": "unavailable",
    "reference_source_interrupted": "interrupted",
    "reference_revision_changed": "processing",
    "native_reference_publication_busy": "processing",
    "native_reference_publication_pending": "processing",
    "native_storage_admission_busy": "processing",
    "native_snapshot_capacity": "processing",
    "native_storage_capacity": "processing",
    "occurrence_identity_conflict": "game",
    "occurrence_unmatched": "game",
    "sgo_occurrence_unavailable": "game",
    "ambiguous_occurrence": "game",
    "reference_period_unverified": "terms",
    "reference_scoring_scope_conflict": "terms",
    "reference_outcome_identity_conflict": "terms",
    "depth_equality_probability_unverified": "terms",
    "depth_grading_partition_unverified": "terms",
    "depth_settlement_unverified": "terms",
    "depth_contract_unverified": "terms",
    "fee_schedule_unverified": "fees",
    "fee_mode_changed": "fees",
    "below_minimum_size": "quantity",
    "displayed_size_unknown": "size_unknown",
    "insufficient_model_depth": "model_depth",
    "odds_outside_range": "price",
}


def comparison_gap(row):
    """Prefer a current publication verdict to the underlying snapshot reason."""
    reason = row.get("eligibility_reason") or (row.get("calculation") or {}).get("reason")
    if reason in {"reference_exact_pair_unavailable", "reference_source_interrupted"} and row.get("reference_gap"):
        return row["reference_gap"]
    return _REASONS.get(reason, "unknown")
