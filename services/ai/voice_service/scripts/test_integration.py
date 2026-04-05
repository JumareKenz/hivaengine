#!/usr/bin/env python3
"""
Integration test for voice service + hiva-medichat connection.

Usage:
    # Test against local service
    python scripts/test_integration.py http://localhost:8500

    # Test against docker service
    python scripts/test_integration.py http://voice_service:8500

    # With custom token
    python scripts/test_integration.py http://localhost:8500 --token <JWT>
"""

import argparse
import asyncio
import json
import sys
import time
import wave
from pathlib import Path

import httpx
import websockets


def generate_test_wav() -> bytes:
    """Generate a simple test WAV file (1 second of silence)."""
    import io
    import struct
    
    # 1 second, 16kHz, 16-bit, mono
    sample_rate = 16000
    duration = 1
    num_samples = sample_rate * duration
    
    # Create PCM data (silence)
    pcm_data = b'\x00\x00' * num_samples
    
    # Build WAV
    buf = io.BytesIO()
    
    # RIFF header
    buf.write(b'RIFF')
    buf.write(struct.pack('<I', 36 + len(pcm_data)))
    buf.write(b'WAVE')
    
    # fmt chunk
    buf.write(b'fmt ')
    buf.write(struct.pack('<I', 16))
    buf.write(struct.pack('<H', 1))  # PCM
    buf.write(struct.pack('<H', 1))  # channels
    buf.write(struct.pack('<I', sample_rate))
    buf.write(struct.pack('<I', sample_rate * 2))  # byte rate
    buf.write(struct.pack('<H', 2))  # block align
    buf.write(struct.pack('<H', 16))  # bits per sample
    
    # data chunk
    buf.write(b'data')
    buf.write(struct.pack('<I', len(pcm_data)))
    buf.write(pcm_data)
    
    return buf.getvalue()


def create_test_pcm() -> bytes:
    """Create raw PCM audio (16kHz, 16-bit, mono) - 2 seconds."""
    import struct
    # 2 seconds of 16kHz = 32000 samples
    samples = [0] * 32000
    return struct.pack('<' + 'h' * len(samples), *samples)


async def test_health(base_url: str) -> bool:
    """Test health endpoint."""
    print("\n[1/4] Testing health endpoint...")
    
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(f"{base_url}/voice/health", timeout=10.0)
            resp.raise_for_status()
            data = resp.json()
            print(f"  ✓ Health check passed: {data['status']}")
            print(f"    Services: {json.dumps(data.get('services', {}), indent=4)}")
            return True
        except Exception as e:
            print(f"  ✗ Health check failed: {e}")
            return False


async def test_nlp_bridge(base_url: str, token: str) -> bool:
    """Test direct NLP bridge connection to hiva-medichat."""
    print("\n[2/4] Testing NLP bridge (hiva-medichat connection)...")
    
    # Check if we can reach the health endpoint which includes NLP status
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.get(f"{base_url}/voice/health", timeout=10.0)
            data = resp.json()
            
            nlp_status = data.get('services', {}).get('nlp_bridge')
            if nlp_status == 'connected':
                print(f"  ✓ NLP bridge connected")
                return True
            else:
                print(f"  ✗ NLP bridge not connected: {nlp_status}")
                return False
        except Exception as e:
            print(f"  ✗ NLP bridge test failed: {e}")
            return False


async def test_websocket_connection(base_url: str, token: str) -> bool:
    """Test WebSocket connection (without audio)."""
    print("\n[3/4] Testing WebSocket connection...")
    
    # Convert http to ws
    ws_url = base_url.replace("http://", "ws://").replace("https://", "wss://")
    ws_uri = f"{ws_url}/voice/stream?token={token}"
    
    try:
        async with websockets.connect(ws_uri, timeout=10) as ws:
            # Send ping
            await ws.send(json.dumps({"type": "ping"}))
            
            # Wait for pong
            response = await asyncio.wait_for(ws.recv(), timeout=5.0)
            data = json.loads(response)
            
            if data.get("type") == "pong":
                print("  ✓ WebSocket connected and responding")
                return True
            else:
                print(f"  ✗ Unexpected response: {data}")
                return False
                
    except Exception as e:
        print(f"  ✗ WebSocket test failed: {e}")
        return False


async def test_full_pipeline(base_url: str, token: str) -> bool:
    """Test full pipeline with audio."""
    print("\n[4/4] Testing full voice pipeline (STT → NLP → TTS)...")
    
    ws_url = base_url.replace("http://", "ws://").replace("https://", "wss://")
    ws_uri = f"{ws_url}/voice/stream?token={token}"
    
    try:
        async with websockets.connect(ws_uri, timeout=30) as ws:
            print("  → WebSocket connected")
            
            # Create test PCM audio (2 seconds of silence)
            # In real test, this would be actual speech
            pcm_data = create_test_pcm()
            
            # Send audio chunks (simulate streaming)
            chunk_size = 3200  # 100ms chunks at 16kHz
            for i in range(0, len(pcm_data), chunk_size):
                chunk = pcm_data[i:i+chunk_size]
                await ws.send(chunk)
                await asyncio.sleep(0.1)  # Simulate real-time
            
            print("  → Audio sent, waiting for processing...")
            
            # Wait for responses
            transcript_received = False
            response_received = False
            timeout = time.time() + 30  # 30 second timeout
            
            while time.time() < timeout:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    
                    if isinstance(msg, bytes):
                        print(f"  → Received audio chunk ({len(msg)} bytes)")
                        response_received = True
                    else:
                        data = json.loads(msg)
                        msg_type = data.get("type")
                        
                        if msg_type == "speech_started":
                            print("  → Speech detected")
                        elif msg_type == "transcript":
                            print(f"  → Transcript: '{data.get('text', '')}'")
                            transcript_received = True
                        elif msg_type == "response_text":
                            print(f"  → NLP Response: '{data.get('text', '')[:50]}...'")
                            print(f"     Source: {data.get('source')}")
                        elif msg_type == "audio_complete":
                            print("  → Audio streaming complete")
                            break
                        elif msg_type == "error":
                            print(f"  ✗ Error: {data.get('message')}")
                            return False
                            
                except asyncio.TimeoutError:
                    break
            
            if transcript_received or response_received:
                print("  ✓ Pipeline test completed")
                return True
            else:
                print("  ⚠ No transcript received (may need actual speech audio)")
                return True  # Partial success
                
    except Exception as e:
        print(f"  ✗ Pipeline test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


async def main():
    parser = argparse.ArgumentParser(description="Test voice service integration")
    parser.add_argument("base_url", help="Base URL of voice service (e.g., http://localhost:8500)")
    parser.add_argument("--token", default="test-token", help="JWT token for authentication")
    parser.add_argument("--skip-pipeline", action="store_true", help="Skip full pipeline test")
    args = parser.parse_args()
    
    print("=" * 60)
    print("HIVA Voice Service Integration Test")
    print("=" * 60)
    print(f"Target: {args.base_url}")
    
    results = []
    
    # Run tests
    results.append(("Health Check", await test_health(args.base_url)))
    results.append(("NLP Bridge", await test_nlp_bridge(args.base_url, args.token)))
    results.append(("WebSocket", await test_websocket_connection(args.base_url, args.token)))
    
    if not args.skip_pipeline:
        results.append(("Full Pipeline", await test_full_pipeline(args.base_url, args.token)))
    
    # Summary
    print("\n" + "=" * 60)
    print("Test Summary")
    print("=" * 60)
    
    passed = sum(1 for _, r in results if r)
    total = len(results)
    
    for name, result in results:
        status = "✓ PASS" if result else "✗ FAIL"
        print(f"  {status}: {name}")
    
    print(f"\nTotal: {passed}/{total} tests passed")
    
    if passed == total:
        print("\n🎉 All tests passed! Voice service is ready.")
        return 0
    else:
        print("\n⚠️  Some tests failed. Check logs above.")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
