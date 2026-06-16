"""
Unit tests for audio utilities.
"""

import numpy as np
import pytest

from app.utils.audio import (
    AudioBuffer,
    AudioConfig,
    convert_to_wav,
    normalize_audio,
    resample_audio,
)


class TestAudioConfig:
    def test_default_config(self):
        config = AudioConfig()
        assert config.sample_rate == 16000
        assert config.channels == 1
        assert config.sample_width == 2

    def test_frame_size(self):
        config = AudioConfig()
        assert config.frame_size == 2  # 1 channel * 2 bytes


class TestAudioBuffer:
    @pytest.mark.asyncio
    async def test_append_and_read(self):
        buffer = AudioBuffer(max_seconds=10)
        chunk = b"\x00\x01" * 100  # 200 bytes
        
        size = await buffer.append(chunk)
        assert size == 200
        
        data = buffer.read()
        assert data == chunk
    
    @pytest.mark.asyncio
    async def test_max_size_overflow(self):
        # Small buffer to test overflow
        config = AudioConfig(sample_rate=1000)  # 1kHz
        buffer = AudioBuffer(max_seconds=1, config=config)  # 2KB max
        
        # Add more than max
        large_chunk = b"\x00" * 5000  # 5KB
        await buffer.append(large_chunk)
        
        # Should be truncated
        assert len(buffer) <= 2000  # 1 second * 1000 * 2 bytes
    
    def test_duration_seconds(self):
        config = AudioConfig(sample_rate=16000)
        buffer = AudioBuffer(config=config)
        
        # 1 second of audio = 32000 bytes (16kHz * 2 bytes)
        buffer._buffer = bytearray(32000)
        assert buffer.duration_seconds == 1.0


class TestAudioConversion:
    def test_convert_to_wav(self):
        # 1 second of 16kHz 16-bit mono = 32000 bytes
        pcm_data = b"\x00\x00" * 16000
        wav = convert_to_wav(pcm_data, sample_rate=16000)
        
        # WAV header is 44 bytes
        assert len(wav) == len(pcm_data) + 44
        
        # Check RIFF header
        assert wav[:4] == b'RIFF'
        assert wav[8:12] == b'WAVE'
        assert wav[12:16] == b'fmt '


class TestResampling:
    def test_same_rate(self):
        audio = np.array([1, 2, 3, 4, 5], dtype=np.float32)
        result = resample_audio(audio, 16000, 16000)
        np.testing.assert_array_equal(audio, result)
    
    def test_downsample(self):
        # 16kHz to 8kHz (should halve length)
        audio = np.linspace(0, 100, 16000, dtype=np.float32)
        result = resample_audio(audio, 16000, 8000)
        assert len(result) == 8000


class TestNormalization:
    def test_normalize_silence(self):
        audio = np.zeros(1000, dtype=np.int16)
        result = normalize_audio(audio, target_db=-20)
        # Silence should remain silence
        assert np.all(result == 0)
    
    def test_normalize_signal(self):
        # Create a loud signal (near int16 max) and normalize down to -20 dBFS
        audio = np.random.randint(20000, 30000, 1000, dtype=np.int16)
        result = normalize_audio(audio, target_db=-20)

        # A loud signal normalized to -20 dBFS should have lower RMS
        original_rms = np.sqrt(np.mean(audio.astype(np.float32) ** 2))
        result_rms = np.sqrt(np.mean(result.astype(np.float32) ** 2))
        assert result_rms < original_rms
