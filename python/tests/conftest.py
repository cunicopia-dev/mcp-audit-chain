import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
VECTORS = REPO / "test" / "vectors" / "chain-v1.json"


def require(env: str) -> bool:
    """CI sets MCP_AUDIT_REQUIRE_<X>=1 so that a test that cannot run fails instead of skipping."""
    return os.environ.get(f"MCP_AUDIT_REQUIRE_{env}") == "1"
