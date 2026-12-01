"""Firebase Realtime Database verification tool for HALO HIL tests.

Provides a zero-dependency REST client, DUT log identity extractor, schema and
timestamp validators, and a standalone CLI for inspecting HALO device telemetry.
"""

from .client import DEFAULT_DB_URL, FirebaseRtdbClient, TimelineRecord
from .dut_context import DutIdentity, extract_dut_identity, extract_identity_from_lines
from .validators import NODE_NAMES, NodeValidationReport, validate_node

__all__ = [
    "DEFAULT_DB_URL",
    "DutIdentity",
    "FirebaseRtdbClient",
    "NODE_NAMES",
    "NodeValidationReport",
    "TimelineRecord",
    "extract_dut_identity",
    "extract_identity_from_lines",
    "validate_node",
]
