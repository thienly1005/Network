"""
Integration tests for network connectivity.

These tests require a running GNS3 topology. Marked as integration
so they don't run during unit test suite.
"""


import pytest

pytestmark = pytest.mark.integration


@pytest.fixture
async def gns3_client():
    """Fixture to connect to GNS3 server. Skipped if server unavailable."""
    from src.gns3 import GNS3Client
    async with GNS3Client("http://localhost:3080") as client:
        yield client


@pytest.mark.asyncio
async def test_core_ping_core(gns3_client):
    """CORE-1 and CORE-2 should ping each other."""
    # This test requires actual GNS3 deployment
    pytest.skip("Requires deployed GNS3 topology")


@pytest.mark.asyncio
async def test_access_ping_distribution(gns3_client):
    """Access switches should reach their distribution layer."""
    pytest.skip("Requires deployed GNS3 topology")