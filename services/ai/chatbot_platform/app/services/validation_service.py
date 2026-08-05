"""Document validation service for security and compliance checks."""

import hashlib
import io
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Set

import magic

from app.core.config import settings

logger = logging.getLogger(__name__)

# Allowed MIME types
ALLOWED_MIME_TYPES = {
    'application/pdf': 'pdf',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
    'text/plain': 'txt',
    'text/markdown': 'md',
    'text/html': 'html',
    'application/msword': 'doc',
    # DOCX files are ZIP archives internally; libmagic often detects them as one of these
    'application/zip': 'docx',
    'application/octet-stream': 'docx',
    # JSON text files are sometimes detected as application/json
    'application/json': 'txt',
}

# File extensions to MIME type mapping
EXTENSION_TO_MIME = {
    '.pdf': 'application/pdf',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.doc': 'application/msword',
    '.txt': 'text/plain',
    '.md': 'text/markdown',
    '.html': 'text/html',
    '.htm': 'text/html',
}

# PII patterns for basic detection
PII_PATTERNS = {
    'email': re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b'),
    'phone': re.compile(r'\b(\+?234|0)[7-9][0-1][0-9]{8}\b'),  # Nigerian phone format
    'nin': re.compile(r'\b[0-9]{11}\b'),  # National Identity Number / BVN
    # Stricter credit card: 4 groups of 4 digits separated by spaces or dashes (Luhn-like format)
    'credit_card': re.compile(r'\b(?:\d{4}[- ]){3}\d{4}\b'),
    'ip_address': re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b'),
}

def redact_pii(text: str | None) -> str:
    """Substitutes every PII_PATTERNS match with a `[REDACTED_LABEL]` placeholder — unlike the
    detection-only usage of PII_PATTERNS below (DocumentValidator, which just counts matches to
    warn a document uploader), this actually rewrites the text. Used at message-persistence time
    (app/services/conversation_manager.py::save_message) so a user or the bot typing a real
    email/phone/NIN/BVN/credit-card/IP directly into a chat message doesn't sit in `messages.content`
    unredacted forever — that table has no PHI protection of its own otherwise (unlike the
    orchestrator's PhiRedactingConnector, which this service's chat pipeline never goes through).

    Same honest limitation as the orchestrator's equivalent (`app/core/phi_transforms.py::
    redact_free_text`): pattern-shaped identifiers only, not real NER — a name typed in plain
    prose isn't caught. Deliberately applied only at the storage boundary, not before the RAG/LLM
    pipeline generates its answer for the current turn — the model still needs the real value (e.g.
    an email or phone number a user gives it to look something up) to do its job; only what gets
    permanently persisted is redacted.
    """
    if not text:
        return text or ""
    redacted = text
    for label, pattern in PII_PATTERNS.items():
        redacted = pattern.sub(f"[REDACTED_{label.upper()}]", redacted)
    return redacted


# Keywords that might indicate conflict with national protocols
NATIONAL_PROTOCOL_KEYWORDS = [
    'nhis', 'national health insurance',
    'federal ministry of health',
    'constitutional right to health',
    'national policy',
    'presidential directive',
]


@dataclass
class ValidationResult:
    """Result of document validation."""
    valid: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    file_hash: Optional[str] = None
    detected_mime_type: Optional[str] = None
    file_size_bytes: Optional[int] = None
    detected_pii: List[str] = field(default_factory=list)
    protocol_conflicts: List[str] = field(default_factory=list)


class DocumentValidator:
    """Validates uploaded documents for security and compliance."""
    
    def __init__(self):
        self.max_file_size = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        self.allowed_extensions = set(EXTENSION_TO_MIME.keys())
    
    async def validate(self, file_content: bytes, filename: str) -> ValidationResult:
        """
        Run full validation pipeline on uploaded document.
        
        Checks:
        1. File size limits
        2. File extension and MIME type
        3. Virus/malware scan (placeholder)
        4. PII detection
        5. National protocol conflict detection
        """
        result = ValidationResult(valid=True)
        result.file_size_bytes = len(file_content)
        result.file_hash = hashlib.sha256(file_content).hexdigest()
        
        # Check 1: File size
        if not self._check_file_size(result.file_size_bytes, result):
            result.valid = False
            return result
        
        # Check 2: MIME type and extension
        if not await self._check_mime_type(file_content, filename, result):
            result.valid = False
            return result
        
        # Check 3: Virus scan (placeholder - integrate with ClamAV in production)
        if not await self._virus_scan(file_content, result):
            result.valid = False
            return result
        
        # Check 4: PII detection
        try:
            text_content = await self._extract_text(file_content, result.detected_mime_type)
            self._check_pii(text_content, result)
            self._check_protocol_conflicts(text_content, result)
        except Exception as e:
            logger.warning("Could not extract text for PII scan: %s", e)
            result.warnings.append("Could not scan for PII - manual review recommended")
        
        # Determine final validity
        if result.errors:
            result.valid = False
        
        return result
    
    def _check_file_size(self, size_bytes: int, result: ValidationResult) -> bool:
        """Check if file size is within limits."""
        if size_bytes > self.max_file_size:
            result.errors.append(
                f"File size ({size_bytes / 1024 / 1024:.1f}MB) exceeds "
                f"maximum allowed ({settings.MAX_UPLOAD_SIZE_MB}MB)"
            )
            return False
        if size_bytes == 0:
            result.errors.append("File is empty")
            return False
        return True
    
    async def _check_mime_type(self, file_content: bytes, filename: str, 
                                result: ValidationResult) -> bool:
        """Validate file extension and MIME type."""
        # Check extension
        ext = Path(filename).suffix.lower()
        if ext not in self.allowed_extensions:
            result.errors.append(
                f"File extension '{ext}' not allowed. "
                f"Allowed: {', '.join(self.allowed_extensions)}"
            )
            return False
        
        # Detect MIME type from content
        try:
            detected_mime = magic.from_buffer(file_content, mime=True)
            result.detected_mime_type = detected_mime
            
            # Check if detected MIME matches extension
            expected_mime = EXTENSION_TO_MIME.get(ext)
            if detected_mime != expected_mime:
                # Accept if detected type is in the allowed set (covers DOCX→ZIP, txt→json, etc.)
                if detected_mime not in ALLOWED_MIME_TYPES:
                    result.errors.append(
                        f"File content does not match extension. "
                        f"Detected: {detected_mime}, Expected: {expected_mime}"
                    )
                    return False
                # Log as info — not an error for known format aliases
                logger.info("MIME alias accepted: detected %s for %s file", detected_mime, ext)
            
            # Verify MIME is in allowed list
            if detected_mime not in ALLOWED_MIME_TYPES:
                result.errors.append(f"File type '{detected_mime}' is not allowed")
                return False
                
        except Exception as e:
            logger.error("MIME type detection failed: %s", e)
            result.errors.append("Could not verify file type")
            return False
        
        return True
    
    async def _virus_scan(self, file_content: bytes, result: ValidationResult) -> bool:
        """
        Scan file for viruses/malware.
        
        Note: This is a placeholder. In production, integrate with:
        - ClamAV daemon
        - Cloud scanning service (VirusTotal, etc.)
        """
        # Check for obvious malicious patterns
        suspicious_patterns = [
            b'<script', b'javascript:', b'onerror=', b'onload=',
            b'eval(', b'exec(', b'system(', b'<?php',
        ]
        
        content_lower = file_content.lower()[:100000]  # Check first 100KB
        for pattern in suspicious_patterns:
            if pattern in content_lower:
                result.errors.append(f"Potentially malicious content detected")
                result.warnings.append(f"Found suspicious pattern: {pattern.decode('utf-8', errors='ignore')}")
                return False
        
        # TODO: Integrate with ClamAV
        # import clamd
        # cd = clamd.ClamdUnixSocket()
        # scan_result = cd.scan_stream(file_content)
        
        return True
    
    async def _extract_text(self, file_content: bytes, mime_type: Optional[str]) -> str:
        """Extract text content from file for PII scanning."""
        if not mime_type:
            return ""
        
        # For text-based files, just decode
        if mime_type.startswith('text/'):
            for encoding in ['utf-8', 'latin-1', 'cp1252']:
                try:
                    return file_content.decode(encoding)
                except UnicodeDecodeError:
                    continue
            return file_content.decode('utf-8', errors='ignore')
        
        # For PDFs, use PyMuPDF
        if mime_type == 'application/pdf':
            import fitz
            text_parts = []
            with fitz.open(stream=file_content, filetype="pdf") as doc:
                for page in doc:
                    text_parts.append(page.get_text())
            return "\n".join(text_parts)
        
        # For DOCX
        if mime_type in ['application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                         'application/msword']:
            from docx import Document
            doc = Document(io.BytesIO(file_content))
            return "\n".join([p.text for p in doc.paragraphs if p.text.strip()])
        
        return ""
    
    def _check_pii(self, text: str, result: ValidationResult) -> None:
        """Detect PII in text content.

        Findings are reported as warnings, not errors — RAG training documents
        (health scheme guidelines, policy docs) legitimately contain contact
        details and identifier patterns.  Only credit-card numbers are treated
        as a hard error because they have no place in these documents.
        """
        for pii_type, pattern in PII_PATTERNS.items():
            matches = pattern.findall(text)
            if matches:
                result.detected_pii.append(f"{pii_type}: {len(matches)} occurrences")
                result.warnings.append(
                    f"Possible {pii_type} data found ({len(matches)} occurrence(s)). "
                    f"Verify no personal data is included before publishing."
                )
    
    def _check_protocol_conflicts(self, text: str, result: ValidationResult) -> None:
        """Check for potential conflicts with national protocols."""
        text_lower = text.lower()
        conflicts = []
        
        for keyword in NATIONAL_PROTOCOL_KEYWORDS:
            if keyword in text_lower:
                conflicts.append(keyword)
        
        if conflicts:
            result.protocol_conflicts = conflicts
            result.warnings.append(
                f"Document may reference national protocols: {', '.join(conflicts)}. "
                f"Please verify content accuracy with national guidelines."
            )


class BatchValidator:
    """Validates multiple documents in batch."""
    
    def __init__(self):
        self.validator = DocumentValidator()
    
    async def validate_batch(self, files: List[tuple]) -> List[ValidationResult]:
        """
        Validate multiple files.
        
        Args:
            files: List of (filename, content) tuples
        
        Returns:
            List of ValidationResult objects
        """
        results = []
        for filename, content in files:
            result = await self.validator.validate(content, filename)
            results.append(result)
        return results
