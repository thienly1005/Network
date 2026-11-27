"""
Pytest configuration for enterprise-3-tier lab tests.
"""

import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "integration: marks tests as requiring GNS3 deployment"
    )


def pytest_collection_modifyitems(config, items):
    # Skip integration tests by default unless --integration flag is passed
    if not config.getoption("--integration", default=False):
        skip_integration = pytest.mark.skip(reason="need --integration option to run")
        for item in items:
            if "integration" in item.keywords:
                item.add_marker(skip_integration)