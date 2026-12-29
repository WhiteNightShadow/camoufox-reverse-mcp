from pathlib import Path
import pytest


@pytest.fixture(autouse=True)
def _allow_pytest_tmp_and_cwd(tmp_path_factory):
    """Allow both the repository working directory and pytest's base temp dir in unit tests.

    Tests that verify zero-config production confinement call
    ``configure_allowed_roots(None)`` explicitly inside the test body.
    """
    from camoufox_reverse_mcp.utils.evidence import configure_allowed_roots

    configure_allowed_roots(
        [str(Path.cwd()), str(tmp_path_factory.getbasetemp())],
        allow_any=False,
    )
    yield
    configure_allowed_roots(None, allow_any=False)


@pytest.fixture
def browser_manager():
    """Create a fresh BrowserManager instance for testing."""
    from camoufox_reverse_mcp.browser import BrowserManager
    mgr = BrowserManager()
    yield mgr


@pytest.fixture
def sample_config():
    """Sample browser launch configuration."""
    return {
        "headless": True,
        "os": "windows",
        "humanize": False,
        "geoip": False,
        "block_images": False,
        "block_webrtc": False,
    }
