"""Pytest configuration - adds src to Python path."""

import sys
from pathlib import Path

# Add src directory to Python path
SRC_PATH = Path(__file__).parent.parent / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))
