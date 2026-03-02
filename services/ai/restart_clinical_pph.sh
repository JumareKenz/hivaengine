#!/bin/bash
# Restart script for Clinical PPH endpoints

echo "🔄 Restarting HIVA AI server to load Clinical PPH routes..."

# Find script directory
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )"
cd "$SCRIPT_DIR"

# Find and kill existing process
PID=$(ps aux | grep "uvicorn app.main:app" | grep -v grep | awk '{print $2}')
if [ ! -z "$PID" ]; then
    echo "   Stopping existing server (PID: $PID)..."
    kill $PID || echo "   ⚠️ Failed to kill process $PID. You might need sudo."
    sleep 2
    # Force kill if still running
    if ps -p $PID > /dev/null 2>&1; then
        kill -9 $PID || echo "   ⚠️ Failed to force kill process $PID."
        sleep 1
    fi
     if ! ps -p $PID > /dev/null 2>&1; then
        echo "   ✓ Server stopped"
    fi
else
    echo "   ℹ️  No existing server found"
fi

# Activate virtual environment
source .venv/bin/activate

# Start server
echo "   Starting server..."
# Use a log file in the current directory or /tmp with a unique name/user ownership if needed.
# Converting to local log file for safety in this environment.
LOG_FILE="./server.log"
nohup uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1 > "$LOG_FILE" 2>&1 &
NEW_PID=$!

sleep 3

# Verify server started
if ps -p $NEW_PID > /dev/null 2>&1; then
    echo "   ✓ Server started (PID: $NEW_PID)"
    echo ""
    echo "✅ Server restarted successfully!"
    echo ""
    echo "📋 Test the endpoint:"
    echo "   curl http://localhost:8000/docs"
    echo ""
    echo "📄 Logs: tail -f $LOG_FILE"
else
    echo "   ✗ Server failed to start. Check logs: $LOG_FILE"
    exit 1
fi
