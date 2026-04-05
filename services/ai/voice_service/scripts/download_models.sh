#!/bin/bash
#
# Download voice models for HIVA Voice Service
# 
# This script downloads:
# - whisper.cpp quantized model (medium, ~500MB)
# - Piper TTS voice model (en_US-lessac-medium, ~60MB)
#
# Usage:
#   ./scripts/download_models.sh [models_directory]

set -e

MODELS_DIR="${1:-./models}"
mkdir -p "$MODELS_DIR"

echo "========================================"
echo "HIVA Voice Service - Model Downloader"
echo "========================================"
echo "Target directory: $MODELS_DIR"
echo ""

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Function to download with progress
download_file() {
    local url="$1"
    local output="$2"
    local description="$3"
    
    echo -e "${YELLOW}Downloading $description...${NC}"
    
    if command -v wget &> /dev/null; then
        wget -q --show-progress -O "$output" "$url"
    elif command -v curl &> /dev/null; then
        curl -L --progress-bar -o "$output" "$url"
    else
        echo -e "${RED}Error: wget or curl required${NC}"
        exit 1
    fi
    
    if [ $? -eq 0 ]; then
        echo -e "${GREEN}✓ Downloaded: $output${NC}"
    else
        echo -e "${RED}✗ Failed to download: $url${NC}"
        return 1
    fi
}

# =============================================================================
# Whisper.cpp Model
# =============================================================================
echo "--- Whisper.cpp Models ---"

WHISPER_VERSION="v1.5.5"
WHISPER_MODEL="ggml-medium-q5_0.bin"
WHISPER_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/$WHISPER_MODEL"

if [ -f "$MODELS_DIR/$WHISPER_MODEL" ]; then
    echo -e "${GREEN}✓ $WHISPER_MODEL already exists${NC}"
else
    download_file "$WHISPER_URL" "$MODELS_DIR/$WHISPER_MODEL" "Whisper medium (quantized, ~500MB)"
fi

echo ""

# =============================================================================
# Piper TTS Voice Model
# =============================================================================
echo "--- Piper TTS Models ---"

PIPER_VOICE="en_US-lessac-medium"
PIPER_BASE_URL="https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_US/lessac/medium"

# Download ONNX model
if [ -f "$MODELS_DIR/${PIPER_VOICE}.onnx" ]; then
    echo -e "${GREEN}✓ ${PIPER_VOICE}.onnx already exists${NC}"
else
    download_file "$PIPER_BASE_URL/${PIPER_VOICE}.onnx" "$MODELS_DIR/${PIPER_VOICE}.onnx" "Piper voice model (~60MB)"
fi

# Download JSON config
if [ -f "$MODELS_DIR/${PIPER_VOICE}.onnx.json" ]; then
    echo -e "${GREEN}✓ ${PIPER_VOICE}.onnx.json already exists${NC}"
else
    download_file "$PIPER_BASE_URL/${PIPER_VOICE}.onnx.json" "$MODELS_DIR/${PIPER_VOICE}.onnx.json" "Piper voice config"
fi

echo ""

# =============================================================================
# Optional: Additional voices
# =============================================================================
echo "--- Optional Additional Voices ---"
echo "To add more Piper voices, visit:"
echo "  https://github.com/rhasspy/piper/blob/master/VOICES.md"
echo ""

# =============================================================================
# Summary
# =============================================================================
echo "========================================"
echo "Download Summary"
echo "========================================"

total_size=0
for file in "$MODELS_DIR"/*.{bin,onnx} 2>/dev/null; do
    if [ -f "$file" ]; then
        size=$(du -h "$file" | cut -f1)
        basename=$(basename "$file")
        echo -e "${GREEN}✓${NC} $basename ($size)"
        
        # Calculate total (rough estimate)
        bytes=$(stat -f%z "$file" 2>/dev/null || stat -c%s "$file" 2>/dev/null || echo 0)
        total_size=$((total_size + bytes))
    fi
done

echo ""
echo "Total model size: ~$((total_size / 1024 / 1024)) MB"
echo ""
echo "Models directory: $(realpath "$MODELS_DIR")"
echo ""
echo -e "${GREEN}All models ready!${NC}"
echo ""
echo "Next steps:"
echo "  1. Install whisper.cpp and piper (or use Docker)"
echo "  2. Set environment variables in .env file"
echo "  3. Run: python -m app.main"
