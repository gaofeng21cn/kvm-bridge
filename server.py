#!/usr/bin/env python3
"""Root stdio MCP entrypoint for KVM Bridge."""

from pathlib import Path
import sys

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kvm_bridge.mcp_server import main  # noqa: E402

if __name__ == "__main__":
    main()
