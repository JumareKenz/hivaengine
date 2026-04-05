"""
Audio processing utilities for voice service.

Handles format conversion, resampling, chunking, and buffer management.
All audio is processed transiently - no persistent storage.
"""

import asyncio  # Bug-1 fix: was incorrectly placed at bottom of file
import io
import logging
import struct
from dataclasses import dataclass
from typing import Generator, Optional

import numpy as np

logger = logging.getLogger("hiva.voice.audio")


@dataclass
class AudioConfig:
    """Audio configuration parameters."""
    sample_rate: int = 16000
    channels: int = 1
    sample_width: int = 2  # 16-bit
    dtype: np.dtype = np.int16

    @property
    def bytes_per_sample(self) -> int:
        return self.sample_width

    @property
    def frame_size(self) -> int:
        """Bytes per frame (sample * channels)."""
        return self.sample_width * self.channels


class AudioBuffer:
    """
    Circular buffer for streaming audio chunks.

    Async-safe for single-producer, single-consumer use with asyncio.
    Automatically discards oldest audio when max size is exceeded.
    """

    def __init__(
        self,
        max_seconds: int = 30,
        config: Optional[AudioConfig] = None,
    ):
        self.config = config or AudioConfig()
        self.max_bytes = max_seconds * self.config.sample_rate * self.config.frame_size
        self._buffer = bytearray()
        # Bug-3 fix: was a boolean flag (`self._lock = False`) — not a real mutex.
        # A bool spin-loop (`while self._lock: await asyncio.sleep(0.001)`) wastes
        # CPU and has subtle ordering issues.  asyncio.Lock() is the correct primitive.
        self._lock = asyncio.Lock()

    async def append(self, chunk: bytes) -> int:
        """
        Append audio chunk to buffer.

        Returns:
            Current buffer size in bytes.
        """
        async with self._lock:
            self._buffer.extend(chunk)

            # Discard oldest audio if exceeding max
            if len(self._buffer) > self.max_bytes:
                excess = len(self._buffer) - self.max_bytes
                self._buffer = self._buffer[excess:]
                logger.warning("Audio buffer overflow, discarded %d bytes", excess)

            return len(self._buffer)

    def read(self) -> bytes:
        """Read all buffered audio as bytes."""
        return bytes(self._buffer)

    def read_numpy(self) -> np.ndarray:
        """Convert buffer to numpy array (int16)."""
        if not self._buffer:
            return np.array([], dtype=self.config.dtype)
        return np.frombuffer(self._buffer, dtype=self.config.dtype)

    def clear(self):
        """Clear the buffer."""
        self._buffer = bytearray()

    def __len__(self) -> int:
        return len(self._buffer)

    @property
    def duration_seconds(self) -> float:
        """Current buffered audio duration in seconds."""
        bytes_per_second = self.config.sample_rate * self.config.frame_size
        return len(self._buffer) / bytes_per_second


def resample_audio(
    audio: np.ndarray,
    orig_sr: int,
    target_sr: int,
) -> np.ndarray:
    """
    Resample audio using linear interpolation.

    Args:
        audio: Input audio array
        orig_sr: Original sample rate
        target_sr: Target sample rate

    Returns:
        Resampled audio array
    """
    if orig_sr == target_sr:
        return audio

    ratio = target_sr / orig_sr
    new_length = int(len(audio) * ratio)

    indices = np.linspace(0, len(audio) - 1, new_length)
    indices_floor = np.floor(indices).astype(np.int64)
    indices_ceil = np.minimum(indices_floor + 1, len(audio) - 1)
    fractions = indices - indices_floor

    resampled = audio[indices_floor] * (1 - fractions) + audio[indices_ceil] * fractions
    return resampled.astype(audio.dtype)


def convert_to_wav(
    audio_data: bytes,
    sample_rate: int = 16000,
    channels: int = 1,
    sample_width: int = 2,
) -> bytes:
    """
    Wrap raw PCM audio in a WAV container.

    Args:
        audio_data: Raw PCM bytes (16-bit)
        sample_rate: Sample rate in Hz
        channels: Number of channels
        sample_width: Sample width in bytes

    Returns:
        WAV format bytes
    """
    buf = io.BytesIO()

    byte_rate = sample_rate * channels * sample_width
    block_align = channels * sample_width
    data_size = len(audio_data)

    buf.write(b"RIFF")
    buf.write(struct.pack("<I", 36 + data_size))
    buf.write(b"WAVE")

    buf.write(b"fmt ")
    buf.write(struct.pack("<I", 16))
    buf.write(struct.pack("<H", 1))   # PCM
    buf.write(struct.pack("<H", channels))
    buf.write(struct.pack("<I", sample_rate))
    buf.write(struct.pack("<I", byte_rate))
    buf.write(struct.pack("<H", block_align))
    buf.write(struct.pack("<H", sample_width * 8))

    buf.write(b"data")
    buf.write(struct.pack("<I", data_size))
    buf.write(audio_data)

    return buf.getvalue()


def chunk_audio(
    audio_data: bytes,
    chunk_duration_ms: int = 100,
    sample_rate: int = 16000,
    sample_width: int = 2,
    channels: int = 1,
) -> Generator[bytes, None, None]:
    """
    Split audio into fixed-duration chunks.

    Yields:
        Audio chunks as bytes
    """
    bytes_per_second = sample_rate * sample_width * channels
    chunk_size = int(bytes_per_second * (chunk_duration_ms / 1000.0))

    for i in range(0, len(audio_data), chunk_size):
        yield audio_data[i:i + chunk_size]


def normalize_audio(audio: np.ndarray, target_db: float = -20.0) -> np.ndarray:
    """Normalize audio to target dBFS level."""
    if audio.dtype == np.int16:
        audio_float = audio.astype(np.float32) / 32768.0
    else:
        audio_float = audio.astype(np.float32)

    rms = np.sqrt(np.mean(audio_float ** 2))
    if rms == 0:
        return audio

    current_db = 20 * np.log10(rms)
    gain = 10 ** ((target_db - current_db) / 20)

    normalized = np.clip(audio_float * gain, -1.0, 1.0)
    return (normalized * 32767).astype(np.int16)


def calculate_rms(audio: np.ndarray) -> float:
    """Calculate RMS of audio signal."""
    if audio.dtype == np.int16:
        audio = audio.astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(audio ** 2)))
