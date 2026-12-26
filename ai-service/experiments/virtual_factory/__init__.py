"""Isolated minimal stateful 6-component open feed-and-cooling simulator."""

from .process_simulator import (
    COMPONENT_SCHEMA,
    EDGE_LIST,
    FIXED_FUTURE_SPLIT_PROTOCOL,
    FORBIDDEN_METADATA_FIELDS,
    INFERENCE_CONTEXT_FIELDS,
    REGIME_PARAMS,
    FaultSpec,
    OpenFeedCoolingSimulator,
    assert_no_metadata_leakage,
    compute_paired_affected_timeline,
)

__all__ = [
    "COMPONENT_SCHEMA",
    "EDGE_LIST",
    "FIXED_FUTURE_SPLIT_PROTOCOL",
    "FORBIDDEN_METADATA_FIELDS",
    "INFERENCE_CONTEXT_FIELDS",
    "REGIME_PARAMS",
    "FaultSpec",
    "OpenFeedCoolingSimulator",
    "assert_no_metadata_leakage",
    "compute_paired_affected_timeline",
]
