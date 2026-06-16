"""
Voice Activity Detection (VAD) service using Silero VAD.

Detects speech in audio stream and triggers end-of-speech events.
Runs entirely on CPU, no GPU required.
"""

import asyncio
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

import numpy as np
import torch

logger = logging.getLogger("hiva.voice.vad")


class VADState(Enum):
    """VAD state machine states."""
    SILENCE = "silence"
    SPEECH = "speech"
    END_OF_SPEECH = "end_of_speech"


@dataclass
class VADConfig:
    """VAD configuration parameters."""
    threshold: float = 0.5           # Speech probability threshold
    min_speech_duration_ms: int = 250  # Minimum speech to consider valid
    min_silence_duration_ms: int = 500  # Silence to trigger end-of-speech
    speech_pad_ms: int = 100         # Padding around detected speech
    max_speech_duration_s: int = 30  # Maximum utterance length


class SileroVADService:
    """
    Silero VAD implementation for streaming audio.
    
    Uses Silero VAD model (ONNX) for efficient CPU inference.
    Implements state machine for speech detection with configurable
    silence detection for end-of-utterance.
    
    Model is loaded once and reused for all sessions.
    """
    
    def __init__(self, config: Optional[VADConfig] = None):
        self.config = config or VADConfig()
        self.model = None
        self.utils = None
        self._initialized = False
        self._lock = asyncio.Lock()
        
    async def initialize(self):
        """Load Silero VAD model (thread-safe)."""
        if self._initialized:
            return
            
        async with self._lock:
            if self._initialized:
                return
                
            try:
                logger.info("Loading Silero VAD model...")
                
                # Load model and utilities
                model, utils = torch.hub.load(
                    repo_or_dir='snakers4/silero-vad',
                    model='silero_vad',
                    force_reload=False,
                    onnx=False  # Use PyTorch for better compatibility
                )
                
                self.model = model
                self.utils = utils
                self._initialized = True
                
                logger.info("✓ Silero VAD model loaded successfully")
                
            except Exception as e:
                logger.error(f"Failed to load Silero VAD: {e}")
                raise
    
    def get_speech_timestamps(
        self,
        audio: np.ndarray,
        sample_rate: int = 16000
    ) -> list:
        """
        Get speech timestamps from audio buffer.
        
        Args:
            audio: Audio array (int16 or float32)
            sample_rate: Sample rate (must be 8000 or 16000)
            
        Returns:
            List of dicts with 'start' and 'end' timestamps (samples)
        """
        if not self._initialized:
            raise RuntimeError("VAD service not initialized")
        
        # Convert to tensor
        if audio.dtype == np.int16:
            audio_tensor = torch.from_numpy(audio.astype(np.float32) / 32768.0)
        else:
            audio_tensor = torch.from_numpy(audio.astype(np.float32))
        
        # Get timestamps using Silero utils
        get_speech_ts = self.utils[0]  # get_speech_timestamps function
        
        timestamps = get_speech_ts(
            audio_tensor,
            self.model,
            threshold=self.config.threshold,
            sampling_rate=sample_rate,
            min_speech_duration_ms=self.config.min_speech_duration_ms,
            min_silence_duration_ms=self.config.min_silence_duration_ms,
            speech_pad_ms=self.config.speech_pad_ms
        )
        
        return timestamps
    
    def is_speech(self, audio_chunk: np.ndarray, sample_rate: int = 16000) -> bool:
        """
        Quick check if audio chunk contains speech.

        Silero VAD requires exactly 512 samples at 16kHz or 256 at 8kHz.
        If the chunk is a different length, take a 512-sample window from
        the middle (most representative for streaming) or average a few
        evenly-spaced frame probabilities.

        Args:
            audio_chunk: Audio chunk (variable length)
            sample_rate: Sample rate

        Returns:
            True if speech detected
        """
        if not self._initialized:
            raise RuntimeError("VAD service not initialized")

        # Convert to 1-D float32 tensor
        if audio_chunk.dtype == np.int16:
            audio = torch.from_numpy(audio_chunk.astype(np.float32) / 32768.0)
        else:
            audio = torch.from_numpy(audio_chunk.astype(np.float32))

        if audio.dim() == 0:
            audio = audio.unsqueeze(0)
        if audio.dim() == 1:
            audio = audio.unsqueeze(0)  # (1, N)

        frame_size = 512 if sample_rate == 16000 else 256
        n_samples = audio.shape[1]

        if n_samples < frame_size:
            # Pad to exact frame size if the chunk is too short
            pad = torch.zeros(1, frame_size - n_samples)
            audio = torch.cat([audio, pad], dim=1)
            with torch.no_grad():
                speech_prob = self.model(audio, sample_rate).item()
            return speech_prob > self.config.threshold

        if n_samples == frame_size:
            with torch.no_grad():
                speech_prob = self.model(audio, sample_rate).item()
            return speech_prob > self.config.threshold

        # For variable-length chunks: average 3 evenly-spaced frame probes
        # to avoid processing every sample (keeps latency < 10ms per chunk)
        step = max(frame_size // 3, 64)
        starts = [0, (n_samples - frame_size) // 2, n_samples - frame_size]
        probs = []
        with torch.no_grad():
            for s in starts:
                frame = audio[:, s:min(s + frame_size, n_samples)]
                if frame.shape[1] < frame_size:
                    pad = torch.zeros(1, frame_size - frame.shape[1])
                    frame = torch.cat([frame, pad], dim=1)
                probs.append(self.model(frame, sample_rate).item())

        speech_prob = sum(probs) / len(probs)
        return speech_prob > self.config.threshold


class StreamingVAD:
    """
    Streaming VAD with state machine for real-time audio.
    
    Accumulates audio chunks and triggers callbacks on state changes:
    - on_speech_start: When speech first detected
    - on_speech_end: When silence detected after speech
    """
    
    def __init__(
        self,
        vad_service: SileroVADService,
        config: Optional[VADConfig] = None,
        on_speech_start: Optional[Callable] = None,
        on_speech_end: Optional[Callable] = None
    ):
        self.vad_service = vad_service
        self.config = config or VADConfig()
        self.on_speech_start = on_speech_start
        self.on_speech_end = on_speech_end
        
        self.state = VADState.SILENCE
        self.audio_buffer: list = []
        self.silence_samples = 0
        self.speech_samples = 0
        self.sample_rate = 16000
        
        # Calculate samples for timing
        self.min_silence_samples = int(
            self.config.min_silence_duration_ms * self.sample_rate / 1000
        )
        self.min_speech_samples = int(
            self.config.min_speech_duration_ms * self.sample_rate / 1000
        )
        self.max_speech_samples = self.config.max_speech_duration_s * self.sample_rate
    
    def reset(self):
        """Reset state machine."""
        self.state = VADState.SILENCE
        self.audio_buffer = []
        self.silence_samples = 0
        self.speech_samples = 0

    def is_speech_active(self) -> bool:
        """Return True if VAD is currently in SPEECH state (used for barge-in detection)."""
        return self.state == VADState.SPEECH
    
    async def process_chunk(self, chunk: np.ndarray) -> Optional[VADState]:
        """
        Process audio chunk and update state.
        
        Args:
            chunk: Audio samples (numpy array)
            
        Returns:
            New state if changed, None otherwise
        """
        # Add to buffer
        self.audio_buffer.append(chunk)
        chunk_len = len(chunk)
        
        # Check for speech in chunk
        is_speech = self.vad_service.is_speech(chunk, self.sample_rate)
        
        prev_state = self.state
        
        if self.state == VADState.SILENCE:
            if is_speech:
                self.speech_samples += chunk_len
                if self.speech_samples >= self.min_speech_samples:
                    self.state = VADState.SPEECH
                    logger.debug("VAD: Speech started")
                    if self.on_speech_start:
                        await self.on_speech_start()
            else:
                # Keep buffer from growing too large during silence
                self.audio_buffer = self.audio_buffer[-10:]
                
        elif self.state == VADState.SPEECH:
            if is_speech:
                self.silence_samples = 0
                self.speech_samples += chunk_len
                
                # Check max duration
                if self.speech_samples >= self.max_speech_samples:
                    self.state = VADState.END_OF_SPEECH
                    logger.debug("VAD: Max duration reached")
                    if self.on_speech_end:
                        await self.on_speech_end(self.get_audio())
                    self.reset()
            else:
                self.silence_samples += chunk_len
                if self.silence_samples >= self.min_silence_samples:
                    self.state = VADState.END_OF_SPEECH
                    logger.debug("VAD: Speech ended (silence detected)")
                    if self.on_speech_end:
                        await self.on_speech_end(self.get_audio())
                    self.reset()
        
        return self.state if self.state != prev_state else None
    
    def get_audio(self) -> np.ndarray:
        """Get accumulated audio as single array."""
        if not self.audio_buffer:
            return np.array([], dtype=np.int16)
        return np.concatenate(self.audio_buffer)


# Global VAD service instance
_vad_service: Optional[SileroVADService] = None


async def get_vad_service() -> SileroVADService:
    """Get or create global VAD service."""
    global _vad_service
    if _vad_service is None:
        _vad_service = SileroVADService()
        await _vad_service.initialize()
    return _vad_service
