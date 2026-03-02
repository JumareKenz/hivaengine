"""
Distributed Tracing & Structured Logging

Provides request correlation across services with trace IDs,
structured JSON logging, and health check aggregation.

Usage:
    from shared.tracing import get_logger, trace_span
    
    logger = get_logger("clinical_pph")
    
    @trace_span("process_claim")
    async def process_claim(claim_id: str):
        logger.info("Processing claim", extra={"claim_id": claim_id})
        ...
"""

import json
import logging
import time
import uuid
from contextvars import ContextVar
from functools import wraps
from typing import Any, Callable, Dict, Optional

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

# Context variables for trace propagation
trace_id_ctx: ContextVar[Optional[str]] = ContextVar("trace_id", default=None)
span_id_ctx: ContextVar[Optional[str]] = ContextVar("span_id", default=None)
parent_span_id_ctx: ContextVar[Optional[str]] = ContextVar("parent_span_id", default=None)
service_name_ctx: ContextVar[str] = ContextVar("service_name", default="unknown")


class StructuredLogFormatter(logging.Formatter):
    """
    JSON log formatter for structured logging.
    
    Outputs logs as JSON with consistent fields for aggregation.
    """
    
    def format(self, record: logging.LogRecord) -> str:
        log_data = {
            "timestamp": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "service": service_name_ctx.get(),
            "trace_id": trace_id_ctx.get(),
            "span_id": span_id_ctx.get(),
        }
        
        # Add exception info if present
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)
        
        # Add extra fields from record
        if hasattr(record, "extra"):
            log_data.update(record.extra)
        
        # Add standard fields if present
        for field in ["duration_ms", "status_code", "user_id", "state_code", "path"]:
            if hasattr(record, field):
                log_data[field] = getattr(record, field)
        
        return json.dumps(log_data, default=str)


def get_logger(name: str) -> logging.Logger:
    """
    Get logger with structured formatting configured.
    
    Args:
        name: Logger name (typically __name__)
        
    Returns:
        Configured logger
    """
    logger = logging.getLogger(name)
    
    # Only add handler if not already configured
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredLogFormatter())
        logger.addHandler(handler)
    
    return logger


class TracingMiddleware(BaseHTTPMiddleware):
    """
    Middleware for distributed tracing.
    
    - Extracts trace_id from incoming requests or generates new one
    - Propagates trace context to outgoing requests
    - Logs request/response with timing
    """
    
    def __init__(
        self,
        app,
        service_name: str,
        exempt_paths: Optional[list] = None
    ):
        super().__init__(app)
        self.service_name = service_name
        self.exempt_paths = set(exempt_paths or ["/health", "/healthz", "/metrics"])
        self.logger = get_logger(f"{service_name}.tracing")
    
    async def dispatch(self, request: Request, call_next):
        # Check if path is exempt
        if any(request.url.path.startswith(p) for p in self.exempt_paths):
            return await call_next(request)
        
        # Extract or generate trace ID
        trace_id = request.headers.get("X-Trace-ID") or str(uuid.uuid4())
        span_id = str(uuid.uuid4())[:16]
        parent_span_id = request.headers.get("X-Span-ID")
        
        # Set context variables
        trace_id_ctx.set(trace_id)
        span_id_ctx.set(span_id)
        parent_span_id_ctx.set(parent_span_id)
        service_name_ctx.set(self.service_name)
        
        # Start timing
        start_time = time.perf_counter()
        
        # Add trace context to request state
        request.state.trace_id = trace_id
        request.state.span_id = span_id
        
        try:
            # Process request
            response = await call_next(request)
            
            # Calculate duration
            duration_ms = (time.perf_counter() - start_time) * 1000
            
            # Log request completion
            self.logger.info(
                f"{request.method} {request.url.path} {response.status_code}",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": round(duration_ms, 2),
                    "user_agent": request.headers.get("user-agent"),
                    "client_ip": request.client.host if request.client else None,
                }
            )
            
            # Add trace headers to response
            response.headers["X-Trace-ID"] = trace_id
            response.headers["X-Span-ID"] = span_id
            
            return response
            
        except Exception as e:
            # Calculate duration even for errors
            duration_ms = (time.perf_counter() - start_time) * 1000
            
            # Log error
            self.logger.error(
                f"{request.method} {request.url.path} failed: {str(e)}",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": round(duration_ms, 2),
                    "error": str(e),
                },
                exc_info=True
            )
            raise


def get_current_trace_id() -> Optional[str]:
    """Get current trace ID from context"""
    return trace_id_ctx.get()


def get_current_span_id() -> Optional[str]:
    """Get current span ID from context"""
    return span_id_ctx.get()


def get_trace_headers() -> Dict[str, str]:
    """
    Get headers for propagating trace context to downstream services.
    
    Returns:
        Dictionary of headers to add to outgoing requests
    """
    headers = {}
    trace_id = trace_id_ctx.get()
    span_id = span_id_ctx.get()
    
    if trace_id:
        headers["X-Trace-ID"] = trace_id
    if span_id:
        headers["X-Span-ID"] = span_id
    
    return headers


class trace_span:
    """
    Context manager and decorator for tracing function execution.
    
    Usage as context manager:
        with trace_span("process_claim", claim_id="123"):
            process_claim()
    
    Usage as decorator:
        @trace_span("process_claim")
        async def process_claim(claim_id: str):
            ...
    """
    
    def __init__(self, operation: str, **extra_fields):
        self.operation = operation
        self.extra_fields = extra_fields
        self.logger = get_logger("trace_span")
        self.start_time: Optional[float] = None
        self.span_id: Optional[str] = None
    
    def __enter__(self):
        self.start_time = time.perf_counter()
        self.span_id = str(uuid.uuid4())[:16]
        span_id_ctx.set(self.span_id)
        
        self.logger.info(
            f"Starting: {self.operation}",
            extra={"operation": self.operation, **self.extra_fields}
        )
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        duration_ms = (time.perf_counter() - self.start_time) * 1000
        
        if exc_val:
            self.logger.error(
                f"Failed: {self.operation}",
                extra={
                    "operation": self.operation,
                    "duration_ms": round(duration_ms, 2),
                    "error": str(exc_val),
                    **self.extra_fields
                },
                exc_info=(exc_type, exc_val, exc_tb)
            )
        else:
            self.logger.info(
                f"Completed: {self.operation}",
                extra={
                    "operation": self.operation,
                    "duration_ms": round(duration_ms, 2),
                    **self.extra_fields
                }
            )
    
    def __call__(self, func: Callable) -> Callable:
        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            with self:
                return await func(*args, **kwargs)
        
        @wraps(func)
        def sync_wrapper(*args, **kwargs):
            with self:
                return func(*args, **kwargs)
        
        # Return appropriate wrapper based on function type
        import asyncio
        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        return sync_wrapper


class HealthAggregator:
    """
    Aggregates health status from multiple services.
    
    Provides unified health check endpoint that queries all services.
    """
    
    def __init__(self, service_urls: Dict[str, str]):
        """
        Initialize health aggregator.
        
        Args:
            service_urls: Dictionary mapping service names to health check URLs
        """
        self.service_urls = service_urls
        self.logger = get_logger("health_aggregator")
    
    async def check_all(self) -> Dict[str, Any]:
        """
        Check health of all services.
        
        Returns:
            Dictionary with overall status and individual service statuses
        """
        import aiohttp
        
        results = {
            "status": "healthy",
            "timestamp": time.time(),
            "services": {}
        }
        
        healthy_count = 0
        
        async with aiohttp.ClientSession() as session:
            for service_name, url in self.service_urls.items():
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as response:
                        if response.status == 200:
                            data = await response.json()
                            results["services"][service_name] = {
                                "status": "healthy",
                                "data": data
                            }
                            healthy_count += 1
                        else:
                            results["services"][service_name] = {
                                "status": "unhealthy",
                                "http_status": response.status
                            }
                            results["status"] = "degraded"
                            
                except Exception as e:
                    results["services"][service_name] = {
                        "status": "unreachable",
                        "error": str(e)
                    }
                    results["status"] = "degraded"
                    self.logger.warning(f"Health check failed for {service_name}: {e}")
        
        results["healthy_count"] = healthy_count
        results["total_count"] = len(self.service_urls)
        
        if healthy_count == 0:
            results["status"] = "critical"
        elif healthy_count < len(self.service_urls):
            results["status"] = "degraded"
        
        return results


# Default service health check URLs (for use with docker-compose)
DEFAULT_SERVICE_URLS = {
    "chatbot_platform": "http://chatbot_platform:8000/health",
    "admin_chat": "http://admin_chat:8001/health",
    "clinical_pph": "http://clinical_pph:8002/health",
    "claims_automation": "http://claims_automation:8003/health",
}


def create_health_endpoint(app, service_name: str, health_check_func: Optional[Callable] = None):
    """
    Create a health check endpoint for a service.
    
    Args:
        app: FastAPI application
        service_name: Name of the service
        health_check_func: Optional custom health check function
    """
    @app.get("/health", tags=["Health"])
    async def health_check():
        status = {
            "status": "healthy",
            "service": service_name,
            "timestamp": time.time(),
        }
        
        if health_check_func:
            try:
                custom_status = await health_check_func()
                status.update(custom_status)
            except Exception as e:
                status["status"] = "unhealthy"
                status["error"] = str(e)
        
        # Add trace info if available
        trace_id = get_current_trace_id()
        if trace_id:
            status["trace_id"] = trace_id
        
        return status
    
    return health_check
