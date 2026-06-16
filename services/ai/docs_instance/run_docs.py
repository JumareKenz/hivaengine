#!/usr/bin/env python3
"""
HIVA Docs Instance - Runs admin_chat with documentation enabled
"""
import os
import sys

# Add admin_chat to path
sys.path.insert(0, '/opt/hiva/services/ai/admin_chat')

# Set docs URLs BEFORE importing main
os.environ['PORT'] = '8002'

# Import admin_chat main
sys.path.insert(0, '/opt/hiva/services/ai/admin_chat')

# Read and patch main.py dynamically
main_path = '/opt/hiva/services/ai/admin_chat/main.py'
with open(main_path, 'r') as f:
    content = f.read()

# Replace the FastAPI initialization to include docs
original = '''app = FastAPI(
    title="Hiva Admin Chat API",
    description="Natural language to SQL analytics for internal staff",
    version="2.1.0",
    lifespan=lifespan
)'''

replacement = '''app = FastAPI(
    title="HIVA Engine API",
    description="Healthcare Intelligence & Analytics Platform - Documentation Instance",
    version="2.1.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json"
)'''

content = content.replace(original, replacement)

# Write to temp file
import tempfile
temp_file = tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False)
temp_file.write(content)
temp_file.close()

# Execute the patched main.py
exec(open(temp_file.name).read())

# Clean up
os.unlink(temp_file.name)
