"""
Integration tests for voice session flow.

Tests the complete pipeline: VAD → STT → NLP → TTS
Uses mocked services to avoid requiring actual models.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from app.core.security import VoiceUser
from app.services.voice_session import VoiceSession, SessionState


@pytest.fixture
def mock_services():
    """Create mock services for testing."""
    stt_service = MagicMock()
    stt_service.transcribe_numpy = AsyncMock(return_value=MagicMock(
        text="How many claims today",
        language="en",
        confidence=0.95,
        duration_ms=2000,
        processing_ms=500
    ))
    
    tts_service = MagicMock()
    async def mock_stream(text, language="en"):
        yield b"audio_chunk_1"
        yield b"audio_chunk_2"
    tts_service.synthesize_streaming = mock_stream
    
    nlp_bridge = MagicMock()
    nlp_bridge.process = AsyncMock(return_value=MagicMock(
        text="There are 150 claims processed today.",
        display_text=None,
        query_type="analytics",
        confidence=0.92,
        source="chatbot_platform",
        error=None
    ))
    
    return {
        "stt": stt_service,
        "tts": tts_service,
        "nlp": nlp_bridge
    }


@pytest.mark.asyncio
async def test_session_pipeline(mock_websocket, mock_voice_user, mock_services):
    """Test complete voice session pipeline."""
    
    # Create session
    session = VoiceSession(
        websocket=mock_websocket,
        user=mock_voice_user,
        session_id="test-123",
        stt_service=mock_services["stt"],
        tts_service=mock_services["tts"],
        nlp_bridge=mock_services["nlp"],
        redis_client=None
    )
    
    # Mock VAD
    with patch('app.services.voice_session.get_vad_service') as mock_vad:
        mock_vad_instance = MagicMock()
        mock_vad.return_value = mock_vad_instance
        
        # Create a mock VAD that triggers speech_end immediately
        mock_streaming_vad = MagicMock()
        mock_streaming_vad.reset = MagicMock()
        mock_streaming_vad.process_chunk = AsyncMock()
        
        # Initialize session
        await session.initialize()
        
        # Simulate receiving audio
        audio_chunk = np.zeros(1600, dtype=np.int16).tobytes()  # 100ms silence
        await session._handle_audio_chunk(audio_chunk)
        
        # Directly test the pipeline
        test_audio = np.zeros(16000, dtype=np.int16)  # 1 second
        await session._process_utterance(test_audio)
        
        # Verify STT was called
        mock_services["stt"].transcribe_numpy.assert_called_once()
        
        # Verify NLP was called
        mock_services["nlp"].process.assert_called_once()
        call_args = mock_services["nlp"].process.call_args
        assert call_args[1]["text"] == "How many claims today"
        
        # Verify messages sent to client
        text_messages = [m for m in mock_websocket.sent_messages if m["type"] == "text"]
        
        # Should have transcript, response_text, and audio_complete
        messages_data = [json.loads(m["data"]) for m in text_messages]
        message_types = [m["type"] for m in messages_data]
        
        assert "transcript" in message_types
        assert "response_text" in message_types
        assert "audio_complete" in message_types
        
        # Check transcript content
        transcript_msg = next(m for m in messages_data if m["type"] == "transcript")
        assert transcript_msg["text"] == "How many claims today"
        
        # Check response content
        response_msg = next(m for m in messages_data if m["type"] == "response_text")
        assert response_msg["text"] == "There are 150 claims processed today."
        
        await session.close()


@pytest.mark.asyncio
async def test_session_empty_transcription(mock_websocket, mock_voice_user, mock_services):
    """Test handling of empty transcription."""
    
    # Mock STT to return empty
    mock_services["stt"].transcribe_numpy = AsyncMock(return_value=MagicMock(
        text="   ",  # Empty/whitespace
        language="en",
        confidence=0.0,
        duration_ms=0,
        processing_ms=100
    ))
    
    session = VoiceSession(
        websocket=mock_websocket,
        user=mock_voice_user,
        session_id="test-empty",
        stt_service=mock_services["stt"],
        tts_service=mock_services["tts"],
        nlp_bridge=mock_services["nlp"],
        redis_client=None
    )
    
    test_audio = np.zeros(16000, dtype=np.int16)
    await session._process_utterance(test_audio)
    
    # NLP should NOT be called for empty transcription
    mock_services["nlp"].process.assert_not_called()
    
    await session.close()


@pytest.mark.asyncio
async def test_session_error_recovery(mock_websocket, mock_voice_user, mock_services):
    """Test error handling and recovery."""
    
    # Mock STT to raise exception
    mock_services["stt"].transcribe_numpy = AsyncMock(side_effect=Exception("STT failed"))
    
    session = VoiceSession(
        websocket=mock_websocket,
        user=mock_voice_user,
        session_id="test-error",
        stt_service=mock_services["stt"],
        tts_service=mock_services["tts"],
        nlp_bridge=mock_services["nlp"],
        redis_client=None
    )
    
    test_audio = np.zeros(16000, dtype=np.int16)
    await session._process_utterance(test_audio)
    
    # Should send error message
    text_messages = [m for m in mock_websocket.sent_messages if m["type"] == "text"]
    messages_data = [json.loads(m["data"]) for m in text_messages]
    
    error_msg = next((m for m in messages_data if m["type"] == "error"), None)
    assert error_msg is not None
    assert "try again" in error_msg["message"].lower()
    
    # Should increment error count
    assert session.metrics.errors == 1
    
    # State should reset to LISTENING
    assert session.state == SessionState.LISTENING
    
    await session.close()


@pytest.mark.asyncio
async def test_session_metrics(mock_websocket, mock_voice_user, mock_services):
    """Test metrics tracking."""
    
    session = VoiceSession(
        websocket=mock_websocket,
        user=mock_voice_user,
        session_id="test-metrics",
        stt_service=mock_services["stt"],
        tts_service=mock_services["tts"],
        nlp_bridge=mock_services["nlp"],
        redis_client=None
    )
    
    # Simulate audio reception
    chunk = np.zeros(1600, dtype=np.int16).tobytes()
    await session._handle_audio_chunk(chunk)
    await session._handle_audio_chunk(chunk)
    
    assert session.metrics.audio_chunks_received == 2
    assert session.metrics.audio_bytes_received == len(chunk) * 2
    
    # Process utterance
    test_audio = np.zeros(16000, dtype=np.int16)
    await session._process_utterance(test_audio)
    
    assert session.metrics.utterances_processed == 1
    assert session.metrics.total_stt_time_ms >= 0
    
    await session.close()
