import asyncio

import pytest
import iroh


@pytest.fixture(autouse=True)
async def _uniffi_event_loop():
    """Sets the loop for async callbacks Rust invokes from its own threads."""
    iroh.iroh_ffi.uniffi_set_default_event_loop(asyncio.get_running_loop())
    yield
