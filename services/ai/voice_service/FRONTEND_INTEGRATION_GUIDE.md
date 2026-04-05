# HIVA Voice Service - Frontend Integration Guide

## Quick Start (5 minutes)

### 1. Get a JWT Token

The voice service requires a valid HIVA JWT token:

```javascript
// Get token from your existing auth system
const token = localStorage.getItem('hiva_token'); 
// or from your auth context
```

### 2. Basic Voice Client

```javascript
class HivaVoiceClient {
  constructor(options = {}) {
    this.baseUrl = options.baseUrl || 'wss://api.hiva.chat';
    this.token = options.token;
    this.onTranscript = options.onTranscript || (() => {});
    this.onResponse = options.onResponse || (() => {});
    this.onAudio = options.onAudio || (() => {});
    this.onError = options.onError || (() => {});
    
    this.ws = null;
    this.audioContext = null;
    this.mediaRecorder = null;
    this.isRecording = false;
  }

  async connect() {
    const wsUrl = `${this.baseUrl}/voice/stream?token=${this.token}`;
    this.ws = new WebSocket(wsUrl);
    
    this.ws.onopen = () => {
      console.log('Voice service connected');
    };
    
    this.ws.onmessage = async (event) => {
      if (event.data instanceof Blob) {
        // Audio chunk received - play it
        await this.playAudioChunk(event.data);
        this.onAudio(event.data);
      } else {
        // JSON message
        const msg = JSON.parse(event.data);
        this.handleMessage(msg);
      }
    };
    
    this.ws.onerror = (error) => {
      console.error('WebSocket error:', error);
      this.onError(error);
    };
    
    this.ws.onclose = () => {
      console.log('Voice service disconnected');
    };
    
    // Wait for connection
    return new Promise((resolve, reject) => {
      this.ws.onopen = resolve;
      this.ws.onerror = reject;
    });
  }

  handleMessage(msg) {
    switch (msg.type) {
      case 'speech_started':
        console.log('🎤 Listening...');
        break;
        
      case 'transcript':
        console.log('📝 You said:', msg.text);
        this.onTranscript(msg.text, msg.is_final);
        break;
        
      case 'response_text':
        console.log('🤖 Assistant:', msg.text);
        this.onResponse({
          text: msg.text,
          source: msg.source,
          confidence: msg.confidence,
          displayText: msg.display_text
        });
        break;
        
      case 'audio_complete':
        console.log('✅ Response complete');
        break;
        
      case 'error':
        console.error('❌ Error:', msg.message);
        this.onError(new Error(msg.message));
        break;
    }
  }

  async startRecording() {
    if (!this.audioContext) {
      this.audioContext = new AudioContext({ sampleRate: 16000 });
    }
    
    const stream = await navigator.mediaDevices.getUserMedia({ 
      audio: {
        sampleRate: 16000,
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true
      } 
    });
    
    const source = this.audioContext.createMediaStreamSource(stream);
    const processor = this.audioContext.createScriptProcessor(4096, 1, 1);
    
    processor.onaudioprocess = (e) => {
      if (!this.isRecording) return;
      
      // Convert to 16-bit PCM
      const inputData = e.inputBuffer.getChannelData(0);
      const pcmData = new Int16Array(inputData.length);
      
      for (let i = 0; i < inputData.length; i++) {
        pcmData[i] = inputData[i] * 32767;
      }
      
      // Send as binary
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        this.ws.send(pcmData.buffer);
      }
    };
    
    source.connect(processor);
    processor.connect(this.audioContext.destination);
    
    this.mediaRecorder = { stream, processor, source };
    this.isRecording = true;
    
    // Notify server to start listening
    this.ws.send(JSON.stringify({ type: 'start_listening' }));
  }

  stopRecording() {
    this.isRecording = false;
    
    if (this.mediaRecorder) {
      const { stream, processor, source } = this.mediaRecorder;
      source.disconnect();
      processor.disconnect();
      stream.getTracks().forEach(track => track.stop());
      this.mediaRecorder = null;
    }
  }

  async playAudioChunk(blob) {
    if (!this.audioContext) return;
    
    const arrayBuffer = await blob.arrayBuffer();
    const audioBuffer = await this.audioContext.decodeAudioData(arrayBuffer);
    
    const source = this.audioContext.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(this.audioContext.destination);
    source.start();
  }

  disconnect() {
    this.stopRecording();
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
    if (this.audioContext) {
      this.audioContext.close();
      this.audioContext = null;
    }
  }
}

// Usage
const voiceClient = new HivaVoiceClient({
  token: 'your-jwt-token',
  onTranscript: (text) => {
    document.getElementById('transcript').textContent = text;
  },
  onResponse: (response) => {
    document.getElementById('response').textContent = response.text;
  }
});

await voiceClient.connect();

// Push-to-talk button
const pttButton = document.getElementById('ptt-button');
pttButton.addEventListener('mousedown', () => voiceClient.startRecording());
pttButton.addEventListener('mouseup', () => voiceClient.stopRecording());
// Touch support for mobile
pttButton.addEventListener('touchstart', (e) => { e.preventDefault(); voiceClient.startRecording(); });
pttButton.addEventListener('touchend', (e) => { e.preventDefault(); voiceClient.stopRecording(); });
```

## React Hook

```javascript
import { useState, useEffect, useRef, useCallback } from 'react';

export const useHivaVoice = (token) => {
  const [isConnected, setIsConnected] = useState(false);
  const [isRecording, setIsRecording] = useState(false);
  const [transcript, setTranscript] = useState('');
  const [response, setResponse] = useState('');
  const [isPlaying, setIsPlaying] = useState(false);
  const [error, setError] = useState(null);
  
  const wsRef = useRef(null);
  const audioContextRef = useRef(null);
  const mediaRecorderRef = useRef(null);
  const audioQueueRef = useRef([]);

  useEffect(() => {
    if (!token) return;
    
    const connect = async () => {
      try {
        const ws = new WebSocket(`wss://api.hiva.chat/voice/stream?token=${token}`);
        
        ws.onopen = () => setIsConnected(true);
        ws.onclose = () => setIsConnected(false);
        ws.onerror = (e) => setError(e);
        
        ws.onmessage = async (event) => {
          if (event.data instanceof Blob) {
            audioQueueRef.current.push(event.data);
            if (!isPlaying) playNextAudio();
          } else {
            const msg = JSON.parse(event.data);
            handleMessage(msg);
          }
        };
        
        wsRef.current = ws;
      } catch (err) {
        setError(err);
      }
    };
    
    connect();
    
    return () => {
      wsRef.current?.close();
      audioContextRef.current?.close();
    };
  }, [token]);

  const handleMessage = (msg) => {
    switch (msg.type) {
      case 'transcript':
        setTranscript(msg.text);
        break;
      case 'response_text':
        setResponse(msg.text);
        setIsPlaying(true);
        break;
      case 'audio_complete':
        setIsPlaying(false);
        break;
      case 'error':
        setError(new Error(msg.message));
        break;
    }
  };

  const playNextAudio = async () => {
    if (audioQueueRef.current.length === 0) return;
    
    const blob = audioQueueRef.current.shift();
    const arrayBuffer = await blob.arrayBuffer();
    
    if (!audioContextRef.current) {
      audioContextRef.current = new AudioContext({ sampleRate: 22050 });
    }
    
    const audioBuffer = await audioContextRef.current.decodeAudioData(arrayBuffer);
    const source = audioContextRef.current.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(audioContextRef.current.destination);
    source.onended = playNextAudio;
    source.start();
  };

  const startRecording = useCallback(async () => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { sampleRate: 16000, channelCount: 1 }
    });
    
    const audioContext = new AudioContext({ sampleRate: 16000 });
    const source = audioContext.createMediaStreamSource(stream);
    const processor = audioContext.createScriptProcessor(4096, 1, 1);
    
    processor.onaudioprocess = (e) => {
      const input = e.inputBuffer.getChannelData(0);
      const pcm = new Int16Array(input.length);
      for (let i = 0; i < input.length; i++) pcm[i] = input[i] * 32767;
      wsRef.current.send(pcm.buffer);
    };
    
    source.connect(processor);
    processor.connect(audioContext.destination);
    
    mediaRecorderRef.current = { stream, processor, source, audioContext };
    setIsRecording(true);
    wsRef.current.send(JSON.stringify({ type: 'start_listening' }));
  }, []);

  const stopRecording = useCallback(() => {
    setIsRecording(false);
    const recorder = mediaRecorderRef.current;
    if (recorder) {
      recorder.source.disconnect();
      recorder.processor.disconnect();
      recorder.stream.getTracks().forEach(t => t.stop());
      recorder.audioContext.close();
      mediaRecorderRef.current = null;
    }
  }, []);

  return {
    isConnected,
    isRecording,
    isPlaying,
    transcript,
    response,
    error,
    startRecording,
    stopRecording
  };
};

// Usage in React component
function VoiceChat() {
  const { isConnected, isRecording, transcript, response, startRecording, stopRecording } = 
    useHivaVoice(localStorage.getItem('hiva_token'));

  return (
    <div className="voice-chat">
      <div className="status">
        {isConnected ? '🟢 Connected' : '🔴 Disconnected'}
      </div>
      
      <button
        className={`ptt-button ${isRecording ? 'recording' : ''}`}
        onMouseDown={startRecording}
        onMouseUp={stopRecording}
        onTouchStart={(e) => { e.preventDefault(); startRecording(); }}
        onTouchEnd={(e) => { e.preventDefault(); stopRecording(); }}
      >
        {isRecording ? '🎤 Recording...' : '🎤 Hold to Speak'}
      </button>
      
      <div className="transcript">
        <strong>You:</strong> {transcript}
      </div>
      
      <div className="response">
        <strong>Assistant:</strong> {response}
      </div>
    </div>
  );
}
```

## WebSocket Protocol Reference

### Connection

```javascript
const ws = new WebSocket('wss://api.hiva.chat/voice/stream?token=<JWT>');
```

**Query Parameters:**
- `token` (required): Valid HIVA JWT token

### Client → Server Messages

**Binary Audio:**
```javascript
// Send 16-bit PCM audio chunks (16kHz, mono)
// Recommended: 100ms chunks (3200 bytes)
const pcmData = new Int16Array(audioSamples);
ws.send(pcmData.buffer);
```

**Control Messages:**
```javascript
// Start fresh listening session
ws.send(JSON.stringify({ type: 'start_listening' }));

// Cancel current processing
ws.send(JSON.stringify({ type: 'cancel' }));

// Ping (keepalive)
ws.send(JSON.stringify({ type: 'ping' }));
```

### Server → Client Messages

| Type | Description | Payload |
|------|-------------|---------|
| `speech_started` | VAD detected speech | `{}` |
| `transcript` | STT result | `{ text, is_final, processing_time_ms }` |
| `response_text` | NLP response | `{ text, source, confidence, display_text }` |
| `audio_complete` | TTS finished | `{}` |
| `error` | Error occurred | `{ message }` |
| `pong` | Ping response | `{}` |

**Binary Audio:**
- Server sends PCM audio chunks (22.05kHz, 16-bit, mono)
- Client should buffer and play sequentially

## UI Component Examples

### Push-to-Talk Button

```jsx
function PushToTalkButton({ onStart, onStop, isRecording }) {
  const [isPressed, setIsPressed] = useState(false);
  
  const handleStart = () => {
    setIsPressed(true);
    onStart();
  };
  
  const handleEnd = () => {
    setIsPressed(false);
    onStop();
  };
  
  return (
    <button
      className={`ptt-button ${isPressed ? 'active' : ''}`}
      onMouseDown={handleStart}
      onMouseUp={handleEnd}
      onMouseLeave={handleEnd}
      onTouchStart={(e) => { e.preventDefault(); handleStart(); }}
      onTouchEnd={(e) => { e.preventDefault(); handleEnd(); }}
      disabled={isRecording && !isPressed}
    >
      {isRecording ? (
        <>
          <span className="recording-indicator">●</span>
          Listening...
        </>
      ) : (
        <>
          <span className="mic-icon">🎤</span>
          Hold to Speak
        </>
      )}
    </button>
  );
}

// CSS
/*
.ptt-button {
  width: 120px;
  height: 120px;
  border-radius: 50%;
  border: none;
  background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
  color: white;
  font-size: 16px;
  cursor: pointer;
  transition: all 0.2s;
  box-shadow: 0 4px 15px rgba(0,0,0,0.2);
}

.ptt-button:active,
.ptt-button.active {
  transform: scale(0.95);
  background: linear-gradient(135deg, #764ba2 0%, #667eea 100%);
}

.recording-indicator {
  display: inline-block;
  animation: pulse 1s infinite;
  color: #ff4757;
}

@keyframes pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.5; }
}
*/
```

### Voice Chat Widget

```jsx
function VoiceChatWidget() {
  const [messages, setMessages] = useState([]);
  const [isRecording, setIsRecording] = useState(false);
  const [isProcessing, setIsProcessing] = useState(false);
  const voiceClientRef = useRef(null);

  useEffect(() => {
    const client = new HivaVoiceClient({
      token: localStorage.getItem('hiva_token'),
      onTranscript: (text) => {
        setMessages(prev => [...prev.slice(0, -1), { 
          type: 'user', 
          text,
          partial: true 
        }]);
      },
      onResponse: (response) => {
        setMessages(prev => [...prev, { 
          type: 'assistant', 
          text: response.text,
          source: response.source 
        }]);
        setIsProcessing(false);
      }
    });
    
    voiceClientRef.current = client;
    client.connect();
    
    return () => client.disconnect();
  }, []);

  const handleStart = async () => {
    setIsRecording(true);
    setIsProcessing(true);
    setMessages(prev => [...prev, { type: 'user', text: '...', partial: true }]);
    await voiceClientRef.current.startRecording();
  };

  const handleStop = () => {
    setIsRecording(false);
    voiceClientRef.current.stopRecording();
  };

  return (
    <div className="voice-chat-widget">
      <div className="messages">
        {messages.map((msg, i) => (
          <div key={i} className={`message ${msg.type}`}>
            {msg.type === 'assistant' && (
              <div className="avatar">🤖</div>
            )}
            <div className="bubble">
              {msg.text}
              {msg.partial && <span className="typing">...</span>}
            </div>
            {msg.type === 'user' && (
              <div className="avatar">👤</div>
            )}
          </div>
        ))}
        {isProcessing && !isRecording && (
          <div className="processing">
            <span className="spinner"></span>
            Processing...
          </div>
        )}
      </div>
      
      <PushToTalkButton
        onStart={handleStart}
        onStop={handleStop}
        isRecording={isRecording}
      />
    </div>
  );
}
```

## Error Handling

```javascript
class HivaVoiceClient {
  handleMessage(msg) {
    switch (msg.type) {
      case 'error':
        // Handle different error types
        if (msg.message.includes('connecting')) {
          // NLP service unavailable
          this.showToast('Network error. Please try again.', 'error');
        } else if (msg.message.includes('repeat')) {
          // STT failed
          this.showToast("I didn't catch that. Please speak clearly.", 'warning');
        } else {
          // Generic error
          this.showToast(msg.message, 'error');
        }
        break;
    }
  }
  
  showToast(message, type = 'info') {
    // Your toast notification implementation
    console.log(`[${type}] ${message}`);
  }
}
```

## Browser Compatibility

| Feature | Chrome | Firefox | Safari | Edge |
|---------|--------|---------|--------|------|
| WebSocket | ✓ | ✓ | ✓ | ✓ |
| getUserMedia | ✓ | ✓ | ✓ | ✓ |
| Web Audio API | ✓ | ✓ | ✓ | ✓ |

**Minimum Versions:**
- Chrome 80+
- Firefox 75+
- Safari 14+
- Edge 80+

## Performance Tips

1. **Audio Buffering**: Buffer 2-3 audio chunks before playing to avoid stuttering
2. **Chunk Size**: Send 100ms audio chunks (3200 bytes) for optimal latency
3. **Connection Reuse**: Keep WebSocket open for entire session
4. **Echo Cancellation**: Enable `echoCancellation: true` in getUserMedia
5. **Visual Feedback**: Show recording indicator immediately on button press

## Security Considerations

- Always use `wss://` (WebSocket Secure) in production
- Store JWT tokens securely (httpOnly cookies preferred)
- Implement token refresh before WebSocket connection
- Sanitize displayed transcripts (XSS prevention)

## Testing

```javascript
// Test audio capture
navigator.mediaDevices.getUserMedia({ audio: true })
  .then(stream => {
    console.log('✓ Microphone access granted');
    stream.getTracks().forEach(t => t.stop());
  })
  .catch(err => {
    console.error('✗ Microphone access denied:', err);
  });

// Test WebSocket connection
const ws = new WebSocket('wss://api.hiva.chat/voice/stream?token=test');
ws.onopen = () => console.log('✓ WebSocket connected');
ws.onerror = (e) => console.error('✗ WebSocket error:', e);
```

## Support

For frontend integration issues:
1. Check browser console for errors
2. Verify JWT token is valid
3. Test microphone permissions
4. Check WebSocket connection status

## Example: Full Integration

See `/examples/voice-chat-demo.html` for a complete working example.
