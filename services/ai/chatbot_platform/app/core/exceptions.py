"""Custom exceptions for the chatbot platform."""


class PlatformError(Exception):
    """Base exception for platform errors."""
    def __init__(self, message: str, status_code: int = 500):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class DocumentProcessingError(PlatformError):
    def __init__(self, message: str):
        super().__init__(message, status_code=422)


class ChatbotNotActiveError(PlatformError):
    def __init__(self, slug: str):
        super().__init__(f"Chatbot '{slug}' is not active", status_code=404)


class QuotaExceededError(PlatformError):
    def __init__(self, resource: str, limit: int):
        super().__init__(f"{resource} quota exceeded (limit: {limit})", status_code=429)


class LLMError(PlatformError):
    def __init__(self, message: str):
        super().__init__(f"LLM service error: {message}", status_code=502)
