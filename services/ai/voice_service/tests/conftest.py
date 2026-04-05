"""
Pytest configuration and fixtures for voice service tests.
"""

import asyncio
from typing import AsyncGenerator

import pytest
import pytest_asyncio


@pytest.fixture(scope="session")
def event_loop():
    """Create event loop for async tests."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture
async def mock_websocket():
    """Mock WebSocket for testing."""
    class MockWebSocket:
        def __init__(self):
            self.sent_messages = []
            self.received_messages = []
            self.closed = False
            self.close_code = None
        
        async def accept(self):
            pass
        
        async def send_text(self, data: str):
            self.sent_messages.append({"type": "text", "data": data})
        
        async def send_bytes(self, data: bytes):
            self.sent_messages.append({"type": "bytes", "data": data})
        
        async def receive(self):
            if self.received_messages:
                return self.received_messages.pop(0)
            return {"type": "websocket.disconnect"}
        
        async def close(self, code: int = 1000):
            self.closed = True
            self.close_code = code
    
    return MockWebSocket()


@pytest.fixture
def mock_voice_user():
    """Mock authenticated user."""
    from app.core.security import VoiceUser
    
    return VoiceUser(
        user_id="test-user-123",
        org_id="test-org-456",
        email="test@hiva.chat",
        permissions=["voice:use"]
    )
