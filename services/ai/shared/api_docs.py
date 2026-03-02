"""
API Documentation Aggregation

Aggregates OpenAPI specs from all services into a unified documentation endpoint.

Usage:
    from shared.api_docs import aggregate_openapi_specs
    
    # In FastAPI app
    @app.get("/api/docs/openapi.json")
    async def get_openapi():
        return aggregate_openapi_specs()
"""

import asyncio
import json
import logging
from typing import Dict, Any, List, Optional
from dataclasses import dataclass
import aiohttp

logger = logging.getLogger(__name__)


@dataclass
class ServiceEndpoint:
    """Service endpoint configuration"""
    name: str
    url: str  # Internal URL (e.g., http://clinical_pph:8002)
    public_path: str  # Public path prefix (e.g., /api/clinical)
    requires_auth: bool = True


# Service registry - internal names and paths
SERVICES = [
    ServiceEndpoint(
        name="Chatbot Platform",
        url="http://chatbot_platform:8000",
        public_path="/api/v1/chatbot",
        requires_auth=False  # Public chatbot access
    ),
    ServiceEndpoint(
        name="Admin Chat",
        url="http://admin_chat:8001",
        public_path="/api/v2/admin",
        requires_auth=True
    ),
    ServiceEndpoint(
        name="Clinical PPH",
        url="http://clinical_pph:8002",
        public_path="/api/v1/clinical",
        requires_auth=True
    ),
    ServiceEndpoint(
        name="Claims Automation",
        url="http://claims_automation:8003",
        public_path="/api/v1/claims",
        requires_auth=True
    ),
]


async def fetch_openapi_spec(session: aiohttp.ClientSession, service: ServiceEndpoint) -> Optional[Dict[str, Any]]:
    """
    Fetch OpenAPI spec from a service.
    
    Args:
        session: aiohttp client session
        service: Service endpoint configuration
        
    Returns:
        OpenAPI spec dict or None if failed
    """
    urls_to_try = [
        f"{service.url}/openapi.json",
        f"{service.url}/api/openapi.json",
        f"{service.url}/docs/openapi.json",
    ]
    
    for url in urls_to_try:
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as response:
                if response.status == 200:
                    spec = await response.json()
                    logger.debug(f"Fetched OpenAPI spec from {service.name} at {url}")
                    return spec
        except Exception as e:
            logger.debug(f"Failed to fetch from {url}: {e}")
            continue
    
    logger.warning(f"Could not fetch OpenAPI spec from {service.name}")
    return None


def transform_paths(spec: Dict[str, Any], service: ServiceEndpoint) -> Dict[str, Any]:
    """
    Transform paths to include service prefix.
    
    Args:
        spec: Original OpenAPI spec
        service: Service endpoint configuration
        
    Returns:
        Transformed spec with prefixed paths
    """
    if "paths" not in spec:
        return spec
    
    transformed_paths = {}
    
    for path, methods in spec["paths"].items():
        # Build new path with service prefix
        if path.startswith("/"):
            new_path = f"{service.public_path}{path}"
        else:
            new_path = f"{service.public_path}/{path}"
        
        # Add authentication requirement to all endpoints if service requires auth
        if service.requires_auth:
            for method, operation in methods.items():
                if isinstance(operation, dict):
                    # Add security requirement
                    if "security" not in operation:
                        operation["security"] = []
                    operation["security"].append({"bearerAuth": []})
                    
                    # Add tag for service identification
                    if "tags" not in operation:
                        operation["tags"] = []
                    if service.name not in operation["tags"]:
                        operation["tags"].insert(0, service.name)
        
        transformed_paths[new_path] = methods
    
    spec["paths"] = transformed_paths
    return spec


async def aggregate_openapi_specs() -> Dict[str, Any]:
    """
    Aggregate OpenAPI specs from all services.
    
    Returns:
        Unified OpenAPI spec
    """
    # Base OpenAPI template
    unified_spec = {
        "openapi": "3.0.0",
        "info": {
            "title": "HIVA AI Services API",
            "description": "Unified API documentation for all HIVA AI services",
            "version": "1.0.0",
            "contact": {
                "name": "HIVA Support",
                "email": "support@hiva.ng"
            }
        },
        "servers": [
            {
                "url": "/",
                "description": "Current server"
            }
        ],
        "paths": {},
        "components": {
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                    "description": "Enter your JWT token"
                },
                "apiKeyAuth": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-API-Key",
                    "description": "Enter your API key"
                }
            },
            "schemas": {},
            "responses": {
                "UnauthorizedError": {
                    "description": "Authentication required",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "detail": {"type": "string"}
                                }
                            }
                        }
                    }
                },
                "ForbiddenError": {
                    "description": "Insufficient permissions",
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "detail": {"type": "string"}
                                }
                            }
                        }
                    }
                }
            }
        },
        "tags": []
    }
    
    # Collect unique tags
    all_tags = []
    
    async with aiohttp.ClientSession() as session:
        for service in SERVICES:
            spec = await fetch_openapi_spec(session, service)
            
            if spec:
                # Transform paths with service prefix
                transformed = transform_paths(spec, service)
                
                # Merge paths
                if "paths" in transformed:
                    unified_spec["paths"].update(transformed["paths"])
                
                # Merge schemas
                if "components" in transformed and "schemas" in transformed["components"]:
                    unified_spec["components"]["schemas"].update(
                        transformed["components"]["schemas"]
                    )
                
                # Collect tags
                if "tags" in transformed:
                    for tag in transformed["tags"]:
                        if tag not in all_tags:
                            all_tags.append(tag)
    
    unified_spec["tags"] = [{"name": tag} for tag in all_tags]
    
    return unified_spec


def generate_swagger_ui_html(openapi_url: str = "/api/docs/openapi.json") -> str:
    """
    Generate Swagger UI HTML page.
    
    Args:
        openapi_url: URL to the OpenAPI spec
        
    Returns:
        HTML string
    """
    return f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>HIVA API Documentation</title>
    <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css">
</head>
<body>
    <div id="swagger-ui"></div>
    <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
    <script>
        SwaggerUIBundle({{
            url: '{openapi_url}',
            dom_id: '#swagger-ui',
            presets: [
                SwaggerUIBundle.presets.apis,
                SwaggerUIBundle.presets.standalone
            ],
            layout: 'BaseLayout',
            deepLinking: true,
            showExtensions: true,
            showCommonExtensions: true,
            persistAuthorization: true
        }});
    </script>
</body>
</html>
"""


# FastAPI integration helpers
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse


def setup_api_docs(app: FastAPI, prefix: str = "/api/docs") -> None:
    """
    Setup API documentation endpoints on a FastAPI app.
    
    Args:
        app: FastAPI application
        prefix: URL prefix for docs endpoints
    """
    
    @app.get(f"{prefix}/openapi.json", tags=["Documentation"])
    async def get_openapi_spec():
        """Get aggregated OpenAPI specification"""
        spec = await aggregate_openapi_specs()
        return JSONResponse(content=spec)
    
    @app.get(f"{prefix}", tags=["Documentation"], response_class=HTMLResponse)
    async def get_swagger_ui():
        """Get Swagger UI HTML page"""
        html = generate_swagger_ui_html(f"{prefix}/openapi.json")
        return HTMLResponse(content=html)
    
    @app.get(f"{prefix}/health", tags=["Documentation"])
    async def get_docs_health():
        """Check health of all service documentation endpoints"""
        healthy_services = []
        unhealthy_services = []
        
        async with aiohttp.ClientSession() as session:
            for service in SERVICES:
                spec = await fetch_openapi_spec(session, service)
                if spec:
                    healthy_services.append(service.name)
                else:
                    unhealthy_services.append(service.name)
        
        return {
            "status": "healthy" if not unhealthy_services else "degraded",
            "healthy_services": healthy_services,
            "unhealthy_services": unhealthy_services,
            "total_services": len(SERVICES)
        }
