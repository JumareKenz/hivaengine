# HIVA Voice Service

Real-time voice interaction microservice for the HIVA Healthcare Intelligence Platform. Provides push-to-talk voice capabilities using fully self-hosted, offline-capable STT (whisper.cpp) and TTS (Piper) with strict NDPR privacy compliance.

## Features

- 🎙️ **Self-hosted STT**: whisper.cpp with quantized models (no cloud dependency)
- 🔊 **Neural TTS**: Piper with high-quality voices (no cloud dependency)
- 🧠 **Smart Routing**: Automatic query routing to chatbot_platform, clinical_pph, or admin_chat
- 🔒 **Privacy First**: Transient audio processing, no raw audio storage, encrypted sessions
- ⚡ **Streaming**: Real-time WebSocket protocol with low latency
- 🌍 **Offline Capable**: Runs entirely on-premises, no internet required
- 📊 **Monitoring**: Prometheus metrics and structured logging

## Architecture

```
┌─────────────┐     WebSocket      ┌─────────────────┐     HTTP      ┌─────────────┐
│   Client    │◄──────────────────►│  Voice Service  │◄─────────────►│  hivamedichat│
│ (Web/Mobile)│   (wss://:8500)    │     (:8500)     │               │   (:8400)    │
└─────────────┘                    └────────┬────────┘               └─────────────┘
                                          │
                    ┌─────────────────────┼─────────────────────┐
                    ▼                     ▼                     ▼
            ┌──────────────┐     ┌──────────────┐     ┌──────────────┐
            │   VAD        │     │    STT       │     │    TTS       │
            │ (Silero)     │────►│ (whisper.cpp)│────►│ (Piper)      │
            └──────────────┘     └──────────────┘     └──────────────┘
```

## Connecting to hivamedichat Assistant

The voice service integrates with the **hivamedichat** medical AI assistant running in the `chatbot_platform` service. This provides clinical, patient, claim, and health-insurance intelligence via voice.

### Integration Flow

1. **Voice Input**: User speaks → audio streamed via WebSocket
2. **STT**: whisper.cpp transcribes to text
3. **NLP Bridge**: Sends text to hivamedichat (`POST /api/v1/chat/hivamedichat`)
4. **Context Persistence**: hivamedichat's `conversation_id` maintains multi-turn memory
5. **TTS**: Piper synthesizes response audio
6. **Voice Output**: Audio streamed back to user

### API Contract

**Endpoint**: `POST http://chatbot_platform:8400/api/v1/chat/hivamedichat`

**Request** (from voice service):
```json
{
  "message": "Patient has fever and joint pain for 3 days",
  "conversation_id": "550e8400-e29b-41d4-a716-446655440000",
  "external_user_id": "field-worker-123",
  "channel": "voice"
}
```

**Response**:
```json
{
  "conversation_id": "550e8400-e29b-41d4-a716-446655440000",
  "answer": "Based on the symptoms described, consider ordering: CBC with differential, malaria rapid test, and typhoid serology. Monitor for jaundice or bleeding.",
  "confidence_level": "high",
  "confidence_score": 0.92,
  "is_grounded": true,
  "citations": [...]
}
```

### Multi-Turn Context

The voice service automatically maintains conversation context:

- **First utterance**: No `conversation_id` → hivamedichat creates new conversation
- **Subsequent utterances**: Same `conversation_id` passed → full context available
- **Session mapping**: Each voice session maps 1:1 to a hivamedichat conversation

```python
# In voice_session.py - automatic context tracking
session_context = {
    "session_id": self.session_id,
    "conversation_id": self.context.hivamedichat_conversation_id,  # Persisted
    "history": self.context.history  # Local fallback
}
```

### Error Handling

The NLP bridge includes robust error handling:

| Error Type | Behavior |
|------------|----------|
| **Timeout** (10s) | Retry up to 3x with exponential backoff |
| **5xx errors** | Retry up to 3x, then fallback TTS message |
| **4xx errors** | No retry, immediate fallback message |
| **Network errors** | Retry with backoff |

**Fallback Message**: *"I'm having trouble connecting to the medical assistant. Please try again in a moment."*

### Internal Authentication

The hivamedichat endpoint (`POST /api/v1/chat/{slug}`) uses the chatbot slug for identification and does **not** require additional JWT authentication for internal cluster traffic. The voice service:

- Runs in the same Docker network as chatbot_platform
- Identifies voice traffic via `channel: "voice"` and `X-Source: voice-service` headers
- Passes `external_user_id` from the voice JWT for audit trails

If hivamedichat adds service-to-service auth in the future, the bridge can be extended to:
- Use internal service tokens (Vault/Istio)
- Forward the user's JWT if needed
- Use mTLS for transport security

### Configuration

```bash
# Environment variables
VOICE_NLP_SERVICE_URL=http://chatbot_platform:8400
VOICE_NLP_ENDPOINT=/api/v1/chat/hivamedichat  # Configured in code
```

### Prometheus Metrics

```
hiva_voice_nlp_request_latency_seconds{endpoint="chat",status="success"}
hiva_voice_nlp_errors_total{error_type="TimeoutException"}
hiva_voice_nlp_success_total
```

## Quick Start

### Prerequisites

- Docker & Docker Compose (recommended)
- Or: Python 3.12+, ffmpeg, whisper.cpp, piper

### Using Docker

```bash
# Build and run
docker build -t hiva-voice .
docker run -p 8500:8500 hiva-voice

# Or with docker-compose (see root docker-compose.yml)
docker-compose up voice_service
```

### Local Development

```bash
# 1. Create virtual environment
cd services/ai/voice_service
python -m venv venv
source venv/bin/activate

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Download models
./scripts/download_models.sh

# 4. Install whisper.cpp and piper
# whisper.cpp: https://github.com/ggerganov/whisper.cpp
# piper: https://github.com/rhasspy/piper

# 5. Set environment variables
cp .env.template .env
# Edit .env with your configuration

# 6. Run
cd ../..
python -m voice_service.app.main
```

## Environment Variables

All variables are prefixed with `VOICE_`:

| Variable | Default | Description |
|----------|---------|-------------|
| `VOICE_PORT` | 8500 | Service port |
| `VOICE_HOST` | 0.0.0.0 | Bind address |
| `VOICE_LOG_LEVEL` | INFO | Logging level |
| `VOICE_REDIS_URL` | redis://localhost:6379/5 | Redis connection |
| `VOICE_JWT_PUBLIC_KEY_PATH` | /opt/hiva/keys/jwt-public.pem | RS256 public key |
| `VOICE_WHISPER_MODEL_PATH` | /app/models/ggml-medium-q5_0.bin | STT model |
| `VOICE_PIPER_MODEL_PATH` | /app/models/en_US-lessac-medium.onnx | TTS model |
| `VOICE_NLP_SERVICE_URL` | http://chatbot_platform:8400 | NLP endpoint |
| `VOICE_SESSION_TIMEOUT_SECONDS` | 300 | Max session duration |

## WebSocket Protocol

### Connection

```javascript
const ws = new WebSocket('wss://api.hiva.chat/voice/stream?token=<JWT_TOKEN>');
```

### Client → Server Messages

**Audio Data:**
```javascript
// Send binary audio chunks (16kHz, 16-bit PCM)
ws.send(audioChunk);  // Uint8Array or Blob
```

**Control Messages:**
```javascript
// Ping/pong
ws.send(JSON.stringify({type: "ping"}));

// Start listening (reset VAD)
ws.send(JSON.stringify({type: "start_listening"}));

// Cancel current processing
ws.send(JSON.stringify({type: "cancel"}));
```

### Server → Client Messages

```javascript
// Speech detection
{type: "speech_started"}

// Transcription result
{
  type: "transcript",
  text: "How many claims today",
  is_final: true,
  processing_time_ms: 500
}

// NLP response
{
  type: "response_text",
  text: "There are 150 claims today",
  display_text: null,  // Structured data for UI
  source: "chatbot_platform",
  confidence: 0.95
}

// Binary audio chunks (TTS)
// ... binary data ...

// Audio complete marker
{type: "audio_complete"}

// Error
{
  type: "error",
  message: "Sorry, could you repeat that?"
}
```

### Example Client Implementation

```javascript
class VoiceClient {
  constructor(token) {
    this.ws = new WebSocket(`wss://api.hiva.chat/voice/stream?token=${token}`);
    this.audioContext = new AudioContext({sampleRate: 16000});
    this.setupHandlers();
  }
  
  setupHandlers() {
    this.ws.onopen = () => console.log('Connected');
    
    this.ws.onmessage = async (event) => {
      if (event.data instanceof Blob) {
        // Audio chunk - play it
        const arrayBuffer = await event.data.arrayBuffer();
        await this.playAudio(arrayBuffer);
      } else {
        // JSON message
        const msg = JSON.parse(event.data);
        this.handleMessage(msg);
      }
    };
  }
  
  handleMessage(msg) {
    switch(msg.type) {
      case 'speech_started':
        console.log('Listening...');
        break;
      case 'transcript':
        console.log('You said:', msg.text);
        break;
      case 'response_text':
        console.log('Assistant:', msg.text);
        break;
      case 'audio_complete':
        console.log('Response complete');
        break;
    }
  }
  
  async sendAudio(audioData) {
    // Convert to 16-bit PCM if needed
    const pcmData = this.convertToPCM(audioData);
    this.ws.send(pcmData);
  }
}
```

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/voice/stream` | WebSocket | Main voice streaming endpoint |
| `/voice/health` | GET | Health check |
| `/voice/metrics` | GET | Prometheus metrics |
| `/voice/session/{id}` | GET | Session info (admin) |

## Privacy & Compliance

### NDPR Compliance

- **Data Minimization**: Only transcripts stored (with TTL), never raw audio
- **Transient Processing**: Audio exists in memory only during processing
- **Encryption**: All Redis data encrypted, WebSocket uses wss://
- **Audit Trail**: Conversation logs with user ID, timestamp, no biometric data
- **Consent**: Explicit consent required via JWT scope

### Security Measures

- JWT RS256 authentication (tokens from chatbot_platform)
- Rate limiting per user/org
- Session timeout (5 min default)
- No audio persistence
- Subprocess isolation for STT/TTS

## Monitoring

### Prometheus Metrics

```
hiva_voice_sessions_total{status="started|completed|error"}
hiva_voice_audio_duration_seconds_bucket
hiva_voice_pipeline_latency_seconds_bucket
```

### Logging

Structured JSON logs in production:
```json
{
  "timestamp": "2024-01-15T10:30:00Z",
  "level": "INFO",
  "logger": "hiva.voice.session",
  "message": "STT completed",
  "session_id": "abc123",
  "user_id": "user456",
  "transcript": "How many claims",
  "latency_ms": 450
}
```

## Testing

```bash
# Run all tests
pytest tests/

# Run unit tests only
pytest tests/unit/

# Run integration tests
pytest tests/integration/

# With coverage
pytest --cov=app --cov-report=html
```

## Example Log Flow

Successful voice interaction round-trip:

```
# 1. Session established
INFO  [hiva.voice.session] Session created: a3f9b2d1 for user field-worker-123
INFO  [hiva.voice.session] Session initialized: a3f9b2d1

# 2. Speech detected
DEBUG [hiva.voice.session] Speech started in session a3f9b2d1
INFO  [hiva.voice.session] Speech ended in session a3f9b2d1, processing...

# 3. STT completed
INFO  [hiva.voice.stt] STT [a3f9b2d1]: 'Patient has fever and joint pain for 3 days' (520ms)

# 4. NLP call to hivamedichat
INFO  [hiva.voice.nlp] NLP request: session=a3f9b2d1, conversation=new, user=field-worker-123, text_len=45
INFO  [hiva.voice.nlp] Session a3f9b2d1: hivamedichat conversation_id=550e8400-e29b-41d4-a716-446655440000
INFO  [hiva.voice.nlp] NLP success: latency=1.245s, conversation=550e8400..., answer_len=180, confidence=high
INFO  [hiva.voice.session] NLP [a3f9b2d1]: source=hivamedichat, time=1245ms, conv=550e8400...

# 5. TTS streaming
INFO  [hiva.voice.tts] TTS [a3f9b2d1]: 12 chunks, 340ms
INFO  [hiva.voice.session] TTS [a3f9b2d1]: 12 chunks, 340ms

# 6. Second turn - context preserved
INFO  [hiva.voice.nlp] NLP request: session=a3f9b2d1, conversation=550e8400..., user=field-worker-123, text_len=12
INFO  [hiva.voice.nlp] NLP success: latency=0.890s, conversation=550e8400..., answer_len=95, confidence=high
```

## Troubleshooting

### Model Loading Issues

```bash
# Verify models downloaded
ls -la models/

# Re-download
./scripts/download_models.sh
```

### High Latency

- Use quantized whisper models (q5_0 recommended)
- Ensure Redis is accessible
- Check NLP service response times
- Enable Piper streaming (chunked output)

### STT Accuracy Issues

- Verify 16kHz input sample rate
- Check audio levels (should be -20dB to -10dB)
- Consider larger whisper model (trade-off with speed)
- Add custom vocabulary if needed

## Integration with HIVA Services

The voice service integrates with existing HIVA microservices:

```yaml
services:
  voice_service:
    build: ./services/ai/voice_service
    ports:
      - "8500:8500"
    environment:
      VOICE_NLP_SERVICE_URL: http://chatbot_platform:8400
      VOICE_REDIS_URL: redis://redis:6379/5
    volumes:
      - ./keys:/opt/hiva/keys:ro
    depends_on:
      - redis
      - chatbot_platform
```

## Roadmap

- [x] MVP: Push-to-talk with STT/TTS
- [ ] Wake-word detection (Porcupine)
- [ ] Multi-language support (Hausa, Yoruba)
- [ ] Voice activity detection improvements
- [ ] Edge deployment (mobile on-device inference)
- [ ] Voice biometrics authentication

## License

Proprietary - HIVA Healthcare Platform

## Support

For issues or questions:
- Create issue in HIVA GitHub repository
- Contact: dev@hiva.chat
