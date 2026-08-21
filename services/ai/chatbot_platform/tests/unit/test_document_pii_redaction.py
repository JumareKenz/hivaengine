"""
`extract_text()` (app/services/document_processor.py) is the single dispatcher both real
ingestion pipelines call before chunking/embedding — process_document(),
reprocess_document_for_faq(), and app/tasks/document_tasks.py::process_document_task all call it.
Redacting there, once, protects every downstream consumer (DocumentChunk.chunk_text, the Qdrant
embeddings) without needing per-pipeline changes. Uses the text/plain path — no real PDF/DOCX
fixture needed to exercise the actual dispatcher end to end.
"""

from app.services.document_processor import extract_text


def test_extract_text_redacts_pii_shaped_content_from_a_plain_text_upload():
    content = (
        b"Patient intake form.\n"
        b"Contact: amina.bello@example.com, phone 08031234567, NIN 12345678901.\n"
        b"Reason for visit: annual checkup."
    )
    text, page_count = extract_text(content, "text/plain")

    assert "amina.bello@example.com" not in text
    assert "08031234567" not in text
    assert "12345678901" not in text
    assert "[REDACTED_EMAIL]" in text
    assert "[REDACTED_PHONE]" in text
    assert "[REDACTED_NIN]" in text
    # Non-PII structural content survives.
    assert "Patient intake form." in text
    assert "Reason for visit: annual checkup." in text
    assert page_count == 1


def test_extract_text_leaves_pii_free_documents_unchanged():
    content = b"This document describes the standard claims submission workflow."
    text, _ = extract_text(content, "text/plain")
    assert text == "This document describes the standard claims submission workflow."


def test_extract_text_redacts_csv_uploads_too():
    """text/csv shares extract_text_from_txt's code path with text/plain — confirm the SUPPORTED_TYPES
    branch for csv also goes through the same redaction, not just the plain-text branch."""
    content = b"name,email\nAmina Bello,amina.bello@example.com"
    text, _ = extract_text(content, "text/csv")
    assert "amina.bello@example.com" not in text
    assert "[REDACTED_EMAIL]" in text
