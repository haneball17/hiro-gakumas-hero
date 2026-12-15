"""Standalone pure-Python core package for ADR-0003."""

from .contracts import (
    CORE_SCHEMA_VERSION,
    SUPPORTED_PROTOCOLS,
    ApprovedCombination,
    Binding,
    ChoiceKind,
    DecisionPoint,
    DualCompareDiff,
    NegotiationResult,
    ProtocolRange,
    R2Choice,
    R2Sample,
    R2Values,
    StatusV1,
    negotiate,
)
from .r2 import IDENTITY_STOP_REASONS, R2_FIELDS, TRUSTED_R2_SOURCE_KINDS, R2Selector, is_hif_r2, validate_r2_sample

__all__ = [
    "CORE_SCHEMA_VERSION",
    "IDENTITY_STOP_REASONS",
    "R2_FIELDS",
    "SUPPORTED_PROTOCOLS",
    "TRUSTED_R2_SOURCE_KINDS",
    "ApprovedCombination",
    "Binding",
    "ChoiceKind",
    "DecisionPoint",
    "DualCompareDiff",
    "NegotiationResult",
    "ProtocolRange",
    "R2Choice",
    "R2Sample",
    "R2Selector",
    "R2Values",
    "StatusV1",
    "is_hif_r2",
    "negotiate",
    "validate_r2_sample",
]
