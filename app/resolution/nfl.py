"""Compatibility exports for the original NFL resolution record contract."""
from app.resolution.core import (
    VERSIONS as VERSIONS,
    VENUES as VENUES,
    MAX_RECORDS as MAX_RECORDS,
    record as record,
    validate as validate,
    emit_records as emit_records,
    target as target,
    binding_error as binding_error,
    value_error as value_error,
    lineage as lineage,
    history as history,
    group as group,
    expectation as expectation,
    resolve as resolve,
)
