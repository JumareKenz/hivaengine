"""
Document processor: parse → chunk → embed → store in pgvector + Qdrant.
Handles PDF, DOCX, TXT, CSV, and HTML files.
Includes FAQ/JSON-aware extraction for Q&A structured content.

This is the Hivadox document-chat capability (PDF/DOCX/scanned-file upload +
RAG chat) — part of the same Hivadox product as the structured-dataset
upload/insight tooling in the orchestrator service, not a separate product.
"""

import hashlib
import io
import json
import logging
import re
import time
from typing import List, Tuple, Optional, Dict, Any

from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session
from app.models.document import Document, DocumentChunk, DocumentStatus
from app.services.embedding_service import embed_texts
from app.services.validation_service import redact_pii

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Startup check: warn if pytesseract is not installed (Fix 2)
# ---------------------------------------------------------------------------
try:
    import pytesseract as _pytesseract  # noqa: F401
    _OCR_AVAILABLE = True
except ImportError:
    _OCR_AVAILABLE = False
    logger.warning(
        "OCR unavailable: pytesseract not installed. "
        "Image-based PDF pages will be skipped. "
        "Install pytesseract and tesseract-ocr for full coverage."
    )

SUPPORTED_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/msword": "docx",
    "text/plain": "txt",
    "text/csv": "csv",
    "text/html": "html",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.ms-powerpoint": "pptx",
}


def compute_file_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ---------------------------------------------------------------------------
# Fix 1 + Fix 2 — PDF extraction via fitz with OCR fallback
# ---------------------------------------------------------------------------

def extract_text_from_pdf(content: bytes) -> Tuple[str, int]:
    """
    Extract text from PDF using PyMuPDF (fitz).

    For pages where extracted text is <50 characters (likely image-only),
    attempts OCR via pytesseract if available. Pages that yield nothing
    from either method are silently skipped — the pipeline continues.

    Returns (full_text, page_count).
    """
    import fitz  # PyMuPDF

    doc = fitz.open(stream=content, filetype="pdf")
    pages = []

    for i, page in enumerate(doc):
        page_text = page.get_text("text")

        if len(page_text.strip()) < 50:
            logger.warning(
                "Page %d: <50 chars extracted — likely image-only page. %s",
                i + 1,
                "Attempting OCR." if _OCR_AVAILABLE else "OCR not available.",
            )

            if _OCR_AVAILABLE:
                try:
                    import pytesseract
                    from PIL import Image

                    pix = page.get_pixmap(dpi=200)
                    img = Image.open(io.BytesIO(pix.tobytes("png")))
                    ocr_text = pytesseract.image_to_string(img, lang="eng")

                    if len(ocr_text.strip()) > 50:
                        logger.info(
                            "Page %d: OCR extracted %d chars", i + 1, len(ocr_text)
                        )
                        page_text = ocr_text
                    else:
                        logger.warning(
                            "Page %d: OCR also returned <50 chars — "
                            "image quality too low or non-text page",
                            i + 1,
                        )
                        page_text = ""
                except Exception as exc:
                    logger.warning("Page %d: OCR failed: %s", i + 1, exc)
                    page_text = ""
            else:
                page_text = ""

        pages.append(page_text)

    page_count = len(doc)
    doc.close()
    return "\n\n".join(p for p in pages if p.strip()), page_count


def extract_text_from_docx(content: bytes) -> Tuple[str, int]:
    """Extract paragraphs AND table cells from DOCX (F10: tables were silently dropped)."""
    from docx import Document as DocxDocument
    doc = DocxDocument(io.BytesIO(content))
    parts: List[str] = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            row_cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if row_cells:
                parts.append(" | ".join(row_cells))
    return "\n\n".join(parts), max(len(parts) // 10, 1)


def extract_text_from_xlsx(content: bytes) -> Tuple[str, int]:
    """Extract cell values from all sheets of an XLSX workbook."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    parts: List[str] = []
    for sheet in wb.worksheets:
        rows = []
        for row in sheet.iter_rows(values_only=True):
            cells = [str(c) for c in row if c is not None and str(c).strip()]
            if cells:
                rows.append(" | ".join(cells))
        if rows:
            parts.append(f"Sheet: {sheet.title}\n" + "\n".join(rows))
    wb.close()
    return "\n\n".join(parts), len(wb.sheetnames)


def extract_text_from_pptx(content: bytes) -> Tuple[str, int]:
    """Extract text from all slides in a PPTX presentation."""
    from pptx import Presentation
    prs = Presentation(io.BytesIO(content))
    slides: List[str] = []
    for i, slide in enumerate(prs.slides, 1):
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    line = "".join(run.text for run in para.runs).strip()
                    if line:
                        texts.append(line)
        if texts:
            slides.append(f"Slide {i}:\n" + "\n".join(texts))
    return "\n\n".join(slides), len(prs.slides)


def extract_text_from_txt(content: bytes) -> Tuple[str, int]:
    import chardet
    detected = chardet.detect(content)
    encoding = detected.get("encoding", "utf-8") or "utf-8"
    text = content.decode(encoding, errors="replace")
    return text, 1


def extract_text_from_html(content: bytes) -> Tuple[str, int]:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(content, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    return soup.get_text(separator="\n", strip=True), 1


def extract_text(content: bytes, content_type: str) -> Tuple[str, int]:
    """The single dispatcher both real ingestion pipelines call as their first step
    (app/services/document_processor.py::process_document and
    app/tasks/document_tasks.py::process_document_task both call this before chunking/embedding) —
    redacting here, once, protects every downstream consumer (DocumentChunk.chunk_text, the Qdrant
    embeddings, the extracted `full_text`) without needing to touch either pipeline separately.
    Unlike message redaction (conversation_manager.save_message, which only redacts at the storage
    boundary because the live LLM call needs the raw value first), there's no equivalent "use it
    live once, then store redacted" step for documents — the extracted text IS what gets searched
    forever after upload, so redaction has to happen at extraction, before chunking/embedding, not
    after."""
    fmt = SUPPORTED_TYPES.get(content_type)
    if fmt == "pdf":
        raw_text, page_count = extract_text_from_pdf(content)
    elif fmt == "docx":
        raw_text, page_count = extract_text_from_docx(content)
    elif fmt in ("txt", "csv"):
        raw_text, page_count = extract_text_from_txt(content)
    elif fmt == "html":
        raw_text, page_count = extract_text_from_html(content)
    elif fmt == "xlsx":
        raw_text, page_count = extract_text_from_xlsx(content)
    elif fmt == "pptx":
        raw_text, page_count = extract_text_from_pptx(content)
    else:
        raise ValueError(f"Unsupported content type: {content_type}")
    return redact_pii(raw_text), page_count


# ---------------------------------------------------------------------------
# Fix 3B — Front-matter stripping
# ---------------------------------------------------------------------------

_TOC_LINE = re.compile(r'.+\.{2,}\d+\s*$')
_DOT_DIGIT_LINE = re.compile(r'^[\.\s\d]+$')
_SHORT_DIGIT_LINE = re.compile(r'^.{1,60}\d\s*$')
_SINGLE_ALPHA = re.compile(r'^\s*[a-zA-Z]\s*$')
_META_KEYWORDS = re.compile(
    r'all rights reserved|isbn|\xa9|copyright|published by|'
    r'printed in|first published|revised',
    re.IGNORECASE,
)
_ADDRESS_KEYWORDS = re.compile(
    r'tel:|fax:|email:|website:|p\.o\.\s*box|p\.m\.b',
    re.IGNORECASE,
)


def _is_front_matter_line(line: str) -> bool:
    return bool(
        _TOC_LINE.match(line)
        or _DOT_DIGIT_LINE.match(line)
        or _SHORT_DIGIT_LINE.match(line)
        or _SINGLE_ALPHA.match(line)
        or _META_KEYWORDS.search(line)
        or _ADDRESS_KEYWORDS.search(line)
    )


def strip_front_matter(text: str, filename: str = "") -> str:
    """
    Remove front-matter paragraphs (TOC entries, copyright notices, address
    blocks, single-character pypdf artifacts) from the beginning of extracted
    document text.

    Rules:
    - A paragraph is removed only if >60% of its non-blank lines match
      at least one front-matter pattern.
    - Paragraphs longer than 800 characters are never removed.
    - Filtering stops after the first 25% of total paragraphs.
    - Logs WARNING if >20% of total text length was removed.
    """
    paragraphs = re.split(r"\n{2,}", text)
    total = len(paragraphs)
    cutoff = max(1, total // 4)  # only inspect first 25%

    original_len = len(text)
    kept: List[str] = []
    removed = 0

    for idx, para in enumerate(paragraphs):
        if idx >= cutoff:
            kept.append(para)
            continue

        # Never remove long paragraphs — they contain real content
        if len(para) > 800:
            kept.append(para)
            continue

        lines = [ln for ln in para.splitlines() if ln.strip()]
        if not lines:
            continue  # drop empty paragraphs regardless

        flagged = sum(1 for ln in lines if _is_front_matter_line(ln))
        if (flagged / len(lines)) > 0.60:
            removed += 1
        else:
            kept.append(para)

    result = "\n\n".join(kept)

    if removed:
        logger.info(
            "Front-matter filter removed %d/%d paragraphs from %s",
            removed, total, filename or "document",
        )

    if original_len:
        removed_pct = (original_len - len(result)) / original_len
        if removed_pct > 0.20:
            logger.warning(
                "Front-matter filter removed >20%% of content — review %s",
                filename or "document",
            )

    return result


# ---------------------------------------------------------------------------
# FAQ/JSON-aware extraction preprocessor (Priority 6)
# ---------------------------------------------------------------------------

# FAQ pattern detection regexes
_QA_PATTERN_1 = re.compile(
    r'^[\s]*Q[:\.]\s*(.+?)\s*[\n\r]+[\s]*A[:\.]\s*(.+?)(?=(?:^[\s]*Q[:\.]\s*)|\Z)',
    re.MULTILINE | re.DOTALL | re.IGNORECASE
)

_QA_PATTERN_2 = re.compile(
    r'^[\s]*Question[:\.]?\s*(.+?)\s*[\n\r]+[\s]*Answer[:\.]?\s*(.+?)(?=(?:^[\s]*Question[:\.]?\s*)|\Z)',
    re.MULTILINE | re.DOTALL | re.IGNORECASE
)

_QA_PATTERN_3 = re.compile(
    r'^[\s]*\d+[\.\)]\s*[\s]*Q[:\.]?\s*(.+?)\s*[\n\r]+[\s]*A[:\.]?\s*(.+?)(?=(?:^[\s]*\d+[\.\)]\s*[\s]*Q[:\.]?\s*)|\Z)',
    re.MULTILINE | re.DOTALL | re.IGNORECASE
)

_FAQ_HEADER_INDICATORS = re.compile(
    r'\b(FAQ|Frequently Asked Questions|Common Questions|Q&A|Questions and Answers)\b',
    re.IGNORECASE
)


def _is_json_content(text: str) -> bool:
    """Check if text appears to be JSON content."""
    text = text.strip()
    if not text:
        return False
    # Look for JSON array or object patterns
    return text.startswith('[') or text.startswith('{')


def _detect_faq_structure(text: str) -> Tuple[bool, float]:
    """
    Detect if text has FAQ/Q&A structure.
    Returns (is_faq, confidence_score).
    """
    if not text or len(text) < 100:
        return False, 0.0
    
    score = 0.0
    indicators = 0
    
    # Check for explicit FAQ headers
    if _FAQ_HEADER_INDICATORS.search(text[:500]):
        score += 0.3
        indicators += 1
    
    # Count Q:A: patterns
    qa_matches = len(_QA_PATTERN_1.findall(text))
    qa_matches += len(_QA_PATTERN_2.findall(text))
    qa_matches += len(_QA_PATTERN_3.findall(text))
    
    if qa_matches >= 3:
        score += 0.4
        indicators += 1
    elif qa_matches >= 1:
        score += 0.2
        indicators += 1
    
    # Check for numbered Q&A lists
    numbered_qa = len(re.findall(r'^\s*\d+[\.\)]\s*[Qq][\s]*[:\.]', text, re.MULTILINE))
    if numbered_qa >= 3:
        score += 0.3
        indicators += 1
    
    return indicators >= 2 and score >= 0.5, score


def _extract_faq_pairs_text(text: str) -> List[Dict[str, str]]:
    """
    Extract Q&A pairs from text using regex patterns.
    Returns list of dicts with 'question' and 'answer' keys.
    """
    pairs = []
    
    # Try different patterns
    patterns = [_QA_PATTERN_1, _QA_PATTERN_2, _QA_PATTERN_3]
    
    for pattern in patterns:
        matches = pattern.findall(text)
        for match in matches:
            if isinstance(match, tuple) and len(match) >= 2:
                question = match[0].strip()
                answer = match[1].strip()
                # Clean up the answer - truncate at next Q marker if present
                answer = re.split(r'\n\s*Q[:\.]', answer, flags=re.IGNORECASE)[0].strip()
                if question and answer and len(question) > 5 and len(answer) > 10:
                    pairs.append({
                        'question': question,
                        'answer': answer,
                        'source': 'text_pattern'
                    })
    
    return pairs


def _extract_faq_pairs_json(text: str) -> List[Dict[str, str]]:
    """
    Extract Q&A pairs from JSON content.
    Supports various JSON structures:
    - [{"question": "...", "answer": "..."}]
    - [{"q": "...", "a": "..."}]
    - [{"label": "...", "value": "..."}]
    - [{"title": "...", "content": "..."}]
    """
    pairs = []
    
    try:
        data = json.loads(text)
        
        # Handle both array and object-wrapped-in-array
        if isinstance(data, dict):
            # Try to find array inside object (e.g., {"faqs": [...]})
            for key in ['faqs', 'questions', 'data', 'items', 'qa', 'faq']:
                if key in data and isinstance(data[key], list):
                    data = data[key]
                    break
        
        if not isinstance(data, list):
            return pairs
        
        for item in data:
            if not isinstance(item, dict):
                continue
            
            question = None
            answer = None
            
            # Try various key combinations
            if 'question' in item:
                question = str(item['question']).strip()
            elif 'q' in item:
                question = str(item['q']).strip()
            elif 'label' in item:
                question = str(item['label']).strip()
            elif 'title' in item:
                question = str(item['title']).strip()
            elif 'query' in item:
                question = str(item['query']).strip()
            
            if 'answer' in item:
                answer = str(item['answer']).strip()
            elif 'a' in item:
                answer = str(item['a']).strip()
            elif 'value' in item:
                answer = str(item['value']).strip()
            elif 'content' in item:
                answer = str(item['content']).strip()
            elif 'response' in item:
                answer = str(item['response']).strip()
            elif 'description' in item:
                answer = str(item['description']).strip()
            elif 'body' in item:
                answer = str(item['body']).strip()
            
            # Also check for nested structures
            if not question and 'metadata' in item and isinstance(item['metadata'], dict):
                if 'question' in item['metadata']:
                    question = str(item['metadata']['question']).strip()
            
            if not answer and 'content' in item and isinstance(item['content'], dict):
                if 'text' in item['content']:
                    answer = str(item['content']['text']).strip()
            
            if question and answer and len(question) > 3 and len(answer) > 5:
                pairs.append({
                    'question': question,
                    'answer': answer,
                    'source': 'json_extract'
                })
    
    except json.JSONDecodeError:
        pass
    except Exception as exc:
        logger.warning("JSON FAQ extraction failed: %s", exc)
    
    return pairs


def _flatten_faq_to_chunks(pairs: List[Dict[str, str]], base_chunk_index: int = 0) -> List[Dict[str, Any]]:
    """
    Convert Q&A pairs to standalone chunks with embedded question text.
    Format: "Question: [Q] Answer: [A]"
    """
    chunks = []
    
    for idx, pair in enumerate(pairs):
        question = pair['question'].strip()
        answer = pair['answer'].strip()
        
        # Create searchable chunk with question embedded
        content = f"Question: {question}\n\nAnswer: {answer}"
        
        chunks.append({
            'content': content,
            'section_heading': f"FAQ: {question[:80]}{'...' if len(question) > 80 else ''}",
            'chunk_index': base_chunk_index + idx,
            'faq_data': {
                'question': question,
                'answer': answer,
                'source': pair.get('source', 'unknown')
            }
        })
    
    return chunks


def extract_faq_content(text: str, dry_run: bool = False) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Main entry point for FAQ extraction.
    
    Args:
        text: Raw document text
        dry_run: If True, only analyze and return what would be extracted
    
    Returns:
        Tuple of (chunks, metadata)
        - chunks: List of FAQ chunks (empty if no FAQ detected)
        - metadata: Dict with detection info, stats, etc.
    """
    metadata = {
        'is_faq': False,
        'confidence': 0.0,
        'detection_method': None,
        'pairs_found': 0,
        'text_patterns_found': 0,
        'json_pairs_found': 0,
        'dry_run': dry_run
    }
    
    if not text or len(text) < 50:
        return [], metadata
    
    chunks = []
    all_pairs = []
    
    # Try JSON extraction first
    if _is_json_content(text):
        json_pairs = _extract_faq_pairs_json(text)
        if json_pairs:
            all_pairs.extend(json_pairs)
            metadata['detection_method'] = 'json'
            metadata['json_pairs_found'] = len(json_pairs)
            logger.info("FAQ JSON extraction: %d pairs found", len(json_pairs))
    
    # Also try text patterns (works for mixed content)
    text_pairs = _extract_faq_structure(text)
    if text_pairs:
        metadata['text_patterns_found'] = len(text_pairs)
        # Avoid duplicates by checking question similarity
        existing_questions = {p['question'].lower().strip() for p in all_pairs}
        for pair in text_pairs:
            q_normalized = pair['question'].lower().strip()
            if q_normalized not in existing_questions:
                all_pairs.append(pair)
                existing_questions.add(q_normalized)
        
        if not metadata['detection_method']:
            metadata['detection_method'] = 'text_pattern'
    
    # Detect FAQ structure even if extraction found nothing
    is_faq, confidence = _detect_faq_structure(text)
    metadata['is_faq'] = is_faq or len(all_pairs) > 0
    metadata['confidence'] = max(confidence, 0.8 if all_pairs else 0.0)
    metadata['pairs_found'] = len(all_pairs)
    
    if all_pairs:
        if not dry_run:
            chunks = _flatten_faq_to_chunks(all_pairs)
            logger.info(
                "FAQ extraction complete: %d pairs → %d chunks",
                len(all_pairs), len(chunks)
            )
        else:
            # In dry run, return metadata about what would be created
            chunks = [{'preview': f"Q: {p['question'][:100]}... A: {p['answer'][:100]}..."} for p in all_pairs]
            logger.info(
                "FAQ extraction (DRY RUN): %d pairs would create %d chunks",
                len(all_pairs), len(all_pairs)
            )
    
    return chunks, metadata


def _extract_faq_structure(text: str) -> List[Dict[str, str]]:
    """Alias for _extract_faq_pairs_text for clarity."""
    return _extract_faq_pairs_text(text)


# ---------------------------------------------------------------------------
# Chunking: Semantic-aware with intelligent boundary detection (Priority 4)
# ---------------------------------------------------------------------------

import numpy as np


def _estimate_tokens(text: str) -> int:
    """Rough token estimation (1 token ≈ 4 characters for English)."""
    return len(text) // 4


def _split_into_sentences(text: str) -> List[str]:
    """Split text into sentences using regex, preserving abbreviations."""
    # Handle common abbreviations
    text = re.sub(r'(?i)(mr|mrs|dr|prof|inc|llc|ltd|et al|e\.g|i\.e|vs|vol|fig|etc)\.', r'\1<ABBR>', text)

    # Split on sentence boundaries
    sentence_endings = r'(?<=[.!?])\s+(?=[A-Z"\'])|(?<=[.!?])\s*\n+|\n{2,}'
    sentences = re.split(sentence_endings, text)

    # Restore abbreviations and clean
    sentences = [s.replace('<ABBR>', '.').strip() for s in sentences if s.strip()]

    return sentences


def _semantic_chunk_text(
    full_text: str,
    target_tokens: int = settings.SEMANTIC_CHUNK_TARGET_TOKENS,
    max_tokens: int = settings.SEMANTIC_CHUNK_MAX_TOKENS,
    similarity_threshold: float = settings.SEMANTIC_SIMILARITY_THRESHOLD,
) -> List[dict]:
    """
    Semantic chunking with topic boundary detection.

    F13 fix: all sentences are embedded in ONE batched call upfront; similarity
    comparisons use the cached matrix — no per-sentence embedding calls.
    """
    if not full_text.strip():
        return []

    # Extract section headings
    lines = full_text.split('\n')
    current_heading = None
    sections = []
    current_section_text: List[str] = []

    for line in lines:
        line = line.strip()
        if len(line) < 100 and (line.isupper() or line.endswith(":") or re.match(r"^#{1,3}\s", line)):
            if current_section_text:
                sections.append((current_heading, '\n'.join(current_section_text)))
            current_heading = line.lstrip("#").strip().rstrip(":")
            current_section_text = []
        else:
            current_section_text.append(line)

    if current_section_text:
        sections.append((current_heading, '\n'.join(current_section_text)))
    if not sections:
        sections = [(None, full_text)]

    # --- Batch-embed ALL sentences once (F13) ---
    all_sentences: List[str] = []
    sentence_meta: List[Tuple[Optional[str], int]] = []  # (section_heading, para_idx)
    for sec_heading, sec_text in sections:
        paragraphs = [p.strip() for p in sec_text.split('\n\n') if p.strip()]
        for para_idx, paragraph in enumerate(paragraphs):
            for sent in _split_into_sentences(paragraph):
                all_sentences.append(sent)
                sentence_meta.append((sec_heading, para_idx))

    # Batch embed
    sent_embeddings: Optional[np.ndarray] = None
    if settings.ENABLE_SEMANTIC_CHUNKING and all_sentences:
        try:
            from app.services.embedding_service import embed_texts as _embed
            sent_embeddings = _embed(all_sentences)  # shape: (N, D) — one call
        except Exception as exc:
            logger.warning("Batch sentence embedding failed: %s — using token-only chunking", exc)
            sent_embeddings = None

    all_chunks: List[dict] = []
    chunk_idx = 0
    current_sentences: List[str] = []
    current_heading_active: Optional[str] = None
    current_tokens = 0

    for i, (sentence, (sec_heading, _para_idx)) in enumerate(zip(all_sentences, sentence_meta)):
        sent_tokens = _estimate_tokens(sentence)

        # Section boundary → flush current chunk
        if sec_heading != current_heading_active and current_sentences:
            all_chunks.append({
                "content": ' '.join(current_sentences),
                "section_heading": current_heading_active,
                "chunk_index": chunk_idx,
            })
            chunk_idx += 1
            current_sentences = []
            current_tokens = 0
        current_heading_active = sec_heading

        # Hard token cap → flush with sentence overlap
        if current_tokens + sent_tokens > max_tokens and current_sentences:
            all_chunks.append({
                "content": ' '.join(current_sentences),
                "section_heading": current_heading_active,
                "chunk_index": chunk_idx,
            })
            chunk_idx += 1
            overlap = current_sentences[-2:] if len(current_sentences) > 2 else current_sentences[-1:]
            current_sentences = overlap + [sentence]
            current_tokens = sum(_estimate_tokens(s) for s in current_sentences)
            continue

        # Semantic topic-break check using cached embeddings
        if (
            sent_embeddings is not None
            and len(current_sentences) >= 3
            and current_tokens >= target_tokens * 0.5
        ):
            # Compare current sentence to the previous two (window-2 context)
            prev_idx = i - 1
            if prev_idx >= 0:
                similarity = float(np.dot(sent_embeddings[prev_idx], sent_embeddings[i]))
                if similarity < similarity_threshold:
                    all_chunks.append({
                        "content": ' '.join(current_sentences),
                        "section_heading": current_heading_active,
                        "chunk_index": chunk_idx,
                    })
                    chunk_idx += 1
                    current_sentences = [sentence]
                    current_tokens = sent_tokens
                    continue

        current_sentences.append(sentence)
        current_tokens += sent_tokens

        # Soft paragraph boundary flush
        if current_tokens >= target_tokens * 0.8 and i + 1 < len(sentence_meta):
            next_para = sentence_meta[i + 1][1]
            if next_para != _para_idx:
                all_chunks.append({
                    "content": ' '.join(current_sentences),
                    "section_heading": current_heading_active,
                    "chunk_index": chunk_idx,
                })
                chunk_idx += 1
                current_sentences = []
                current_tokens = 0

    if current_sentences:
        all_chunks.append({
            "content": ' '.join(current_sentences),
            "section_heading": current_heading_active,
            "chunk_index": chunk_idx,
        })

    for i, chunk in enumerate(all_chunks):
        chunk["chunk_index"] = i

    logger.info(
        "semantic_chunking sentences=%d chunks=%d",
        len(all_sentences), len(all_chunks),
    )
    return all_chunks


def chunk_text(
    full_text: str,
    chunk_size: int = settings.CHUNK_SIZE,
    chunk_overlap: int = settings.CHUNK_OVERLAP,
) -> List[dict]:
    """
    Split text into overlapping chunks with semantic boundary awareness.

    If ENABLE_SEMANTIC_CHUNKING is True, uses intelligent boundary detection.
    Otherwise falls back to paragraph-aware mechanical chunking.
    """
    if settings.ENABLE_SEMANTIC_CHUNKING:
        try:
            semantic_chunks = _semantic_chunk_text(full_text)
            if semantic_chunks:
                return semantic_chunks
        except Exception as exc:
            logger.warning("Semantic chunking failed (falling back to legacy): %s", exc)

    # Legacy chunking (mechanical, paragraph-aware)
    chunks = []
    current_heading = None

    paragraphs = re.split(r"\n{2,}", full_text)
    current_chunk = ""
    current_idx = 0

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        if len(para) < 100 and (
            para.isupper()
            or para.endswith(":")
            or re.match(r"^#{1,3}\s", para)
        ):
            current_heading = para.lstrip("#").strip().rstrip(":")

        if len(current_chunk) + len(para) + 2 > chunk_size and current_chunk:
            chunks.append({
                "content": current_chunk.strip(),
                "section_heading": current_heading,
                "chunk_index": current_idx,
            })
            current_idx += 1
            overlap_text = current_chunk[-chunk_overlap:] if chunk_overlap else ""
            current_chunk = overlap_text + "\n\n" + para
        else:
            current_chunk = (current_chunk + "\n\n" + para) if current_chunk else para

    if current_chunk.strip():
        chunks.append({
            "content": current_chunk.strip(),
            "section_heading": current_heading,
            "chunk_index": current_idx,
        })

    return chunks


# ---------------------------------------------------------------------------
# Fix 4 — Qdrant writer (mirrors document_tasks._index_in_qdrant exactly)
# ---------------------------------------------------------------------------

async def _write_to_qdrant(
    org_id: str,
    chatbot_id: str,
    document_id: str,
    chunks: List[dict],
    embeddings: list,
) -> None:
    """
    Upsert document chunks into the per-org Qdrant collection.
    Collection is created if it does not yet exist.
    Raises on error — caller wraps in try/except.
    """
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, PointStruct, VectorParams

    client = QdrantClient(host=settings.QDRANT_HOST, port=settings.QDRANT_PORT, check_compatibility=False)
    collection_name = f"state_{org_id}"

    try:
        client.get_collection(collection_name)
    except Exception:
        client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(
                size=settings.EMBEDDING_DIMENSION,
                distance=Distance.COSINE,
            ),
        )

    points = []
    for chunk_data, embedding in zip(chunks, embeddings):
        # SHA-256 first 32 hex chars → format as UUID (stable across processes, no MD5)
        raw = hashlib.sha256(
            f"{document_id}:{chunk_data['chunk_index']}".encode()
        ).hexdigest()[:32]
        point_id = f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
        points.append(
            PointStruct(
                id=point_id,
                vector=embedding.tolist() if hasattr(embedding, "tolist") else embedding,
                payload={
                    "text": chunk_data["content"],
                    "chatbot_id": chatbot_id,
                    "document_id": document_id,
                    "chunk_index": chunk_data["chunk_index"],
                },
            )
        )

    batch_size = 100
    for i in range(0, len(points), batch_size):
        client.upsert(
            collection_name=collection_name,
            points=points[i : i + batch_size],
        )

    logger.info(
        "Wrote %d chunks to Qdrant collection %s", len(points), collection_name
    )


# ---------------------------------------------------------------------------
# Main ingestion entry-point
# ---------------------------------------------------------------------------

async def process_document(
    document_id: str, 
    file_content: bytes,
    dry_run: bool = False
) -> Dict[str, Any]:
    """
    Full document processing pipeline (called from API and Celery).
    Parse → strip front-matter → FAQ extraction (new) → chunk → embed → pgvector → Qdrant.
    
    Args:
        document_id: UUID of the document to process
        file_content: Raw file bytes
        dry_run: If True, analyze content and return what would change without writing to DB
    
    Returns:
        Dict with processing results and metadata (especially in dry_run mode)
    """
    start_time = time.time()
    result = {
        'document_id': document_id,
        'dry_run': dry_run,
        'status': 'pending',
        'faq_detected': False,
        'faq_pairs': 0,
        'chunks_created': 0,
        'faq_chunks': 0,
        'regular_chunks': 0,
        'preview': []
    }

    async with async_session() as db:
        try:
            # Mark as processing
            await db.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(status=DocumentStatus.PROCESSING)
            )
            await db.commit()

            # Load document record
            from sqlalchemy import select
            _doc_row = await db.execute(
                select(Document).where(Document.id == document_id)
            )
            doc = _doc_row.scalar_one()

            # Resolve org_id for Qdrant collection (Fix 4)
            from app.models.chatbot import Chatbot
            _chatbot_row = await db.execute(
                select(Chatbot.organization_id).where(Chatbot.id == doc.chatbot_id)
            )
            org_id = str(_chatbot_row.scalar_one())

            # Extract text
            full_text, page_count = extract_text(file_content, doc.content_type)
            if not full_text.strip():
                raise ValueError("No text content extracted from document")

            # Strip front-matter before chunking (Fix 3B)
            full_text = strip_front_matter(full_text, filename=doc.filename)
            if not full_text.strip():
                raise ValueError(
                    "No text content remained after front-matter filtering"
                )

            # FAQ/JSON-aware extraction (NEW)
            faq_chunks, faq_metadata = extract_faq_content(full_text, dry_run=dry_run)
            result['faq_detected'] = faq_metadata['is_faq']
            result['faq_pairs'] = faq_metadata['pairs_found']
            result['faq_confidence'] = faq_metadata['confidence']
            result['faq_detection_method'] = faq_metadata['detection_method']
            
            if dry_run and faq_chunks:
                # In dry run mode, just return preview of what would be created
                result['preview'] = [c.get('preview', c.get('content', ''))[:200] for c in faq_chunks[:5]]
                result['status'] = 'dry_run_complete'
                result['message'] = f"FAQ content detected: {faq_metadata['pairs_found']} pairs would create {len(faq_chunks)} chunks"
                logger.info(
                    "Document %s dry run: FAQ=%s, pairs=%d, method=%s",
                    document_id,
                    faq_metadata['is_faq'],
                    faq_metadata['pairs_found'],
                    faq_metadata['detection_method']
                )
                return result
            
            # Chunk remaining content (if FAQ extraction didn't consume everything)
            if faq_metadata['is_faq'] and faq_metadata['pairs_found'] > 0:
                # Remove extracted Q+A pairs (both question AND answer) from remaining
                # text to prevent double-indexing. (F17: previously only removed question.)
                remaining_text = full_text
                for pair in faq_chunks:
                    if 'faq_data' in pair:
                        q_text = re.escape(pair['faq_data']['question'].strip())
                        a_text = re.escape(pair['faq_data']['answer'].strip()[:200])
                        # Remove question occurrence
                        remaining_text = re.sub(q_text, '', remaining_text, count=1)
                        # Remove answer occurrence (first 200 chars is sufficient anchor)
                        remaining_text = re.sub(a_text, '', remaining_text, count=1)
                
                # Get regular chunks from remaining content
                regular_chunks = chunk_text(remaining_text) if remaining_text.strip() else []
                
                # Combine: FAQ chunks first, then regular chunks
                all_chunks = faq_chunks + regular_chunks
                # Re-index
                for i, chunk in enumerate(all_chunks):
                    chunk['chunk_index'] = i
                
                chunks = all_chunks
                result['faq_chunks'] = len(faq_chunks)
                result['regular_chunks'] = len(regular_chunks)
                logger.info(
                    "Document %s: %d FAQ chunks + %d regular chunks",
                    document_id, len(faq_chunks), len(regular_chunks)
                )
            else:
                # Standard chunking for non-FAQ documents
                chunks = chunk_text(full_text)
                result['regular_chunks'] = len(chunks)
            
            if not chunks:
                raise ValueError("No chunks generated from document text")
            
            result['chunks_created'] = len(chunks)

            # Embed all chunks
            chunk_texts_list = [c["content"] for c in chunks]
            embeddings = embed_texts(chunk_texts_list)

            # Store chunks in pgvector
            for chunk_data, embedding in zip(chunks, embeddings):
                db_chunk = DocumentChunk(
                    document_id=doc.id,
                    chatbot_id=doc.chatbot_id,
                    chunk_index=chunk_data["chunk_index"],
                    content=chunk_data["content"],
                    embedding=embedding.tolist(),
                    section_heading=chunk_data.get("section_heading"),
                )
                db.add(db_chunk)

            await db.flush()

            # Populate tsvector for BM25 / full-text search
            await db.execute(
                text("""
                    UPDATE document_chunks
                    SET search_vector = to_tsvector('english', content)
                    WHERE document_id = :doc_id AND search_vector IS NULL
                """),
                {"doc_id": str(document_id)},
            )

            # Write to Qdrant — failure sets INDEXING_PARTIAL, not READY (F9)
            qdrant_ok = False
            try:
                await _write_to_qdrant(
                    org_id=org_id,
                    chatbot_id=str(doc.chatbot_id),
                    document_id=str(doc.id),
                    chunks=chunks,
                    embeddings=embeddings,
                )
                qdrant_ok = True
            except Exception as qdrant_err:
                logger.error(
                    "qdrant_write_failed chunks=%d collection=state_%s error=%s",
                    len(chunks), org_id, qdrant_err,
                )

            # Update document status
            processing_time_ms = int((time.time() - start_time) * 1000)
            final_status = DocumentStatus.READY if qdrant_ok else DocumentStatus.INDEXING_PARTIAL
            await db.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(
                    status=final_status,
                    chunk_count=len(chunks),
                    page_count=page_count,
                    processing_time_ms=processing_time_ms,
                )
            )
            await db.commit()
            
            result['status'] = 'completed'
            result['processing_time_ms'] = processing_time_ms
            result['chunk_count'] = len(chunks)
            
            logger.info(
                "Document %s processed: %d chunks in %dms (FAQ: %s)",
                document_id,
                len(chunks),
                processing_time_ms,
                faq_metadata.get('is_faq', False)
            )
            
            return result

        except Exception as e:
            logger.error("Document processing failed for %s: %s", document_id, e)
            await db.rollback()
            
            result['status'] = 'failed'
            result['error'] = str(e)
            
            if not dry_run:
                async with async_session() as db2:
                    await db2.execute(
                        update(Document)
                        .where(Document.id == document_id)
                        .values(
                            status=DocumentStatus.FAILED,
                            error_message=str(e)[:1000],
                        )
                    )
                    await db2.commit()
            
            if dry_run:
                return result
            raise


# ---------------------------------------------------------------------------
# Reprocessing helper for FAQ extraction on existing documents
# ---------------------------------------------------------------------------

async def reprocess_document_for_faq(
    document_id: str,
    db: AsyncSession,
    dry_run: bool = True
) -> Dict[str, Any]:
    """
    Reprocess an existing document to apply FAQ extraction.
    
    This is useful for existing documents that were processed before
    FAQ extraction was enabled.
    
    Args:
        document_id: UUID of the document to reprocess
        db: Database session
        dry_run: If True, show what would change without modifying DB
    
    Returns:
        Dict with reprocessing results
    """
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload
    
    result = {
        'document_id': document_id,
        'dry_run': dry_run,
        'status': 'pending',
        'action_taken': None
    }
    
    try:
        # Load document with its current chunks
        doc_result = await db.execute(
            select(Document)
            .options(joinedload(Document.chunks))
            .where(Document.id == document_id)
        )
        doc = doc_result.unique().scalar_one_or_none()
        
        if not doc:
            result['status'] = 'error'
            result['error'] = 'Document not found'
            return result
        
        result['current_chunk_count'] = len(doc.chunks) if doc.chunks else 0
        result['filename'] = doc.filename
        
        # Check if document content is accessible
        if doc.file_path:
            # Try to read from file path
            try:
                with open(doc.file_path, 'rb') as f:
                    file_content = f.read()
            except Exception as e:
                result['status'] = 'error'
                result['error'] = f'Cannot read file: {str(e)}'
                return result
        else:
            result['status'] = 'error'
            result['error'] = 'Document file not accessible (no file_path)'
            return result
        
        # Extract and analyze
        full_text, page_count = extract_text(file_content, doc.content_type)
        if not full_text.strip():
            result['status'] = 'error'
            result['error'] = 'No text content extracted'
            return result
        
        # Run FAQ extraction
        faq_chunks, faq_metadata = extract_faq_content(full_text, dry_run=dry_run)
        
        result['faq_detected'] = faq_metadata['is_faq']
        result['faq_pairs'] = faq_metadata['pairs_found']
        result['faq_confidence'] = faq_metadata['confidence']
        result['faq_detection_method'] = faq_metadata['detection_method']
        result['new_chunk_count'] = len(faq_chunks)
        
        if not faq_metadata['is_faq'] or faq_metadata['pairs_found'] == 0:
            result['status'] = 'complete'
            result['action_taken'] = 'no_faq_detected'
            result['message'] = 'No FAQ structure detected in document'
            return result
        
        if dry_run:
            result['status'] = 'dry_run_complete'
            result['action_taken'] = 'would_reprocess'
            result['preview'] = [
                {
                    'question': c.get('faq_data', {}).get('question', '')[:100],
                    'answer_preview': c.get('faq_data', {}).get('answer', '')[:150] + '...'
                }
                for c in faq_chunks[:3]
            ]
            result['message'] = (
                f"DRY RUN: Would replace {result['current_chunk_count']} chunks "
                f"with {len(faq_chunks)} FAQ-aware chunks"
            )
            return result
        
        # Actually reprocess (not in dry run mode)
        # Delete old chunks
        if doc.chunks:
            for chunk in doc.chunks:
                await db.delete(chunk)
            await db.flush()
        
        # Process with FAQ extraction enabled
        process_result = await process_document(
            document_id=document_id,
            file_content=file_content,
            dry_run=False
        )
        
        result['status'] = 'reprocessed'
        result['action_taken'] = 'replaced_with_faq_chunks'
        result['final_chunk_count'] = process_result.get('chunk_count', 0)
        result['message'] = 'Document reprocessed with FAQ extraction'
        
    except Exception as e:
        logger.error("FAQ reprocessing failed for %s: %s", document_id, e)
        result['status'] = 'error'
        result['error'] = str(e)
        await db.rollback()
    
    return result
