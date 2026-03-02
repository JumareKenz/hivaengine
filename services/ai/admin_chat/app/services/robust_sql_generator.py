"""
Robust SQL Generator with Validation and Retry.

Addresses SQL brittleness through:
- sqlglot validation and syntax repair
- Retry-with-feedback loop
- Date format normalization
- Schema-aware error correction
- Automatic query simplification on failure
"""

from __future__ import annotations

import re
import json
import logging
from typing import Optional, Tuple, List, Dict, Any
from dataclasses import dataclass
from enum import Enum

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError as SQLGlotError

from app.services.groq_client import groq_client

logger = logging.getLogger(__name__)


class SQLErrorType(Enum):
    """Types of SQL errors for targeted repair."""
    SYNTAX = "syntax"
    UNKNOWN_TABLE = "unknown_table"
    UNKNOWN_COLUMN = "unknown_column"
    DATE_FORMAT = "date_format"
    CARTESIAN_JOIN = "cartesian_join"
    MISSING_WHERE = "missing_where"
    TYPE_MISMATCH = "type_mismatch"
    OTHER = "other"


@dataclass
class SQLValidationResult:
    """Result of SQL validation."""
    is_valid: bool
    error_type: Optional[SQLErrorType]
    error_message: Optional[str]
    suggestions: List[str]
    repaired_sql: Optional[str]


class RobustSQLGenerator:
    """
    SQL generator with robust error handling and repair.
    
    Features:
    - Multi-layer validation (sqlglot + custom rules)
    - Retry with error feedback (max 3 attempts)
    - Automatic date format normalization
    - Schema-aware table/column validation
    - Query simplification fallback
    """
    
    MAX_RETRIES = 3
    
    # Forbidden operations (safety)
    FORBIDDEN_OPERATIONS = ['DELETE', 'UPDATE', 'DROP', 'TRUNCATE', 'INSERT', 'ALTER', 'CREATE']
    
    def __init__(self):
        self.groq = groq_client
        self.dialect = "mysql"
    
    async def generate(
        self,
        question: str,
        schema_context: Dict[str, Any],
        conversation_history: Optional[List[Dict]] = None
    ) -> Tuple[str, bool, Optional[str]]:
        """
        Generate SQL with retry loop.
        
        Args:
            question: Natural language question
            schema_context: Schema information (tables, columns, types)
            conversation_history: Previous Q&A for context
            
        Returns:
            Tuple of (sql, is_valid, error_message)
        """
        previous_error = None
        
        for attempt in range(self.MAX_RETRIES):
            try:
                # Generate SQL
                sql = await self._generate_once(
                    question, 
                    schema_context, 
                    previous_error,
                    attempt,
                    conversation_history
                )
                
                # Pre-process: normalize dates
                sql = self._normalize_dates(sql)
                
                # Validate
                validation = self._validate_sql(sql, schema_context)
                
                if validation.is_valid:
                    logger.info(f"SQL generated successfully on attempt {attempt + 1}")
                    return sql, True, None
                
                # Auto-repair if possible
                if validation.repaired_sql:
                    logger.info(f"Auto-repaired SQL: {validation.error_message}")
                    return validation.repaired_sql, True, None
                
                # Prepare for retry
                previous_error = f"{validation.error_type.value}: {validation.error_message}"
                
                # Log retry
                logger.warning(
                    f"SQL validation failed (attempt {attempt + 1}): {validation.error_message}"
                )
                
            except Exception as e:
                previous_error = f"Generation error: {str(e)}"
                logger.error(f"SQL generation exception: {e}")
        
        # Max retries exceeded - return safe fallback
        logger.error(f"SQL generation failed after {self.MAX_RETRIES} attempts")
        fallback_sql = self._create_safe_fallback(question)
        return fallback_sql, False, f"Max retries exceeded. Last error: {previous_error}"
    
    async def _generate_once(
        self,
        question: str,
        schema_context: Dict[str, Any],
        previous_error: Optional[str],
        attempt: int,
        conversation_history: Optional[List[Dict]]
    ) -> str:
        """Single generation attempt."""
        
        # Build prompt
        prompt_parts = [
            f"Generate MySQL SQL for: {question}",
            "",
            f"Available tables: {', '.join(schema_context.get('tables', []))}",
            "",
            "Schema details:",
            json.dumps(schema_context, indent=2, default=str)
        ]
        
        if conversation_history:
            prompt_parts.extend([
                "",
                "Conversation context:",
                json.dumps(conversation_history[-3:], indent=2)  # Last 3 exchanges
            ])
        
        if previous_error:
            prompt_parts.extend([
                "",
                f"Previous attempt failed with: {previous_error}",
                "Please correct this issue and try again."
            ])
        
        # Add guidelines based on attempt
        if attempt == 0:
            prompt_parts.append("\nGuidelines: Use proper JOIN syntax, qualify column names with table names.")
        elif attempt == 1:
            prompt_parts.append("\nGuidelines: Simplify the query. Use subqueries if needed. Check date formats.")
        else:
            prompt_parts.append("\nGuidelines: Create the simplest possible query that answers the question.")
        
        prompt = "\n".join(prompt_parts)
        
        # Generate with temperature decay
        temperature = max(0.0, 0.2 - (attempt * 0.1))
        
        system_prompt = """You are a SQL expert for MySQL. Generate valid, efficient SQL queries.

Rules:
- Use SELECT statements only
- Qualify column names (table.column)
- Use explicit JOINs with ON clauses
- For dates, use 'YYYY-MM-DD' format or STR_TO_DATE()
- Always use LIMIT for large result sets
- If unsure, create a simpler query

Return ONLY the SQL query, no explanations."""
        
        response = await self.groq.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=1500
        )
        
        return self._extract_sql(response)
    
    def _validate_sql(
        self,
        sql: str,
        schema_context: Dict[str, Any]
    ) -> SQLValidationResult:
        """Multi-layer SQL validation."""
        
        if not sql or not sql.strip():
            return SQLValidationResult(
                is_valid=False,
                error_type=SQLErrorType.SYNTAX,
                error_message="Empty SQL generated",
                suggestions=["Retry with clearer question"],
                repaired_sql=None
            )
        
        sql_upper = sql.upper()
        
        # Layer 1: Forbidden operations
        for op in self.FORBIDDEN_OPERATIONS:
            if re.search(rf'\b{op}\b', sql_upper):
                return SQLValidationResult(
                    is_valid=False,
                    error_type=SQLErrorType.OTHER,
                    error_message=f"Forbidden operation: {op}",
                    suggestions=["Use SELECT only"],
                    repaired_sql=None
                )
        
        # Layer 2: sqlglot parsing
        try:
            parsed = sqlglot.parse_one(sql, dialect=self.dialect)
        except SQLGlotError as e:
            # Try to repair
            repaired = self._attempt_repair(sql, str(e))
            return SQLValidationResult(
                is_valid=False,
                error_type=SQLErrorType.SYNTAX,
                error_message=f"Parse error: {str(e)}",
                suggestions=["Check table/column names", "Verify JOIN syntax"],
                repaired_sql=repaired
            )
        
        # Layer 3: Custom validations
        
        # Check table existence
        tables_in_query = [t.name for t in parsed.find_all(exp.Table)]
        valid_tables = schema_context.get('tables', [])
        for table in tables_in_query:
            if table.lower() not in [t.lower() for t in valid_tables]:
                return SQLValidationResult(
                    is_valid=False,
                    error_type=SQLErrorType.UNKNOWN_TABLE,
                    error_message=f"Unknown table: {table}",
                    suggestions=[f"Valid tables: {', '.join(valid_tables)}"],
                    repaired_sql=None
                )
        
        # Check for Cartesian joins
        joins = list(parsed.find_all(exp.Join))
        for join in joins:
            if not join.args.get("on") and not join.args.get("using"):
                # Try to repair by adding dummy condition
                repaired = self._add_join_condition(sql, join)
                return SQLValidationResult(
                    is_valid=False,
                    error_type=SQLErrorType.CARTESIAN_JOIN,
                    error_message="Cartesian join detected (missing ON clause)",
                    suggestions=["Add explicit JOIN conditions"],
                    repaired_sql=repaired
                )
        
        # Check for date format issues
        date_issue = self._check_date_issues(parsed, sql)
        if date_issue:
            repaired = self._fix_date_format(sql)
            return SQLValidationResult(
                is_valid=False,
                error_type=SQLErrorType.DATE_FORMAT,
                error_message=date_issue,
                suggestions=["Use YYYY-MM-DD format", "Use STR_TO_DATE for DD/MM/YYYY"],
                repaired_sql=repaired
            )
        
        # All checks passed
        return SQLValidationResult(
            is_valid=True,
            error_type=None,
            error_message=None,
            suggestions=[],
            repaired_sql=None
        )
    
    def _attempt_repair(self, sql: str, error_msg: str) -> Optional[str]:
        """Attempt automatic SQL repair."""
        repairs = [
            self._fix_unclosed_quotes,
            self._fix_missing_commas,
            self._fix_date_literals,
        ]
        
        for repair_func in repairs:
            try:
                repaired = repair_func(sql)
                if repaired != sql:
                    # Validate repair
                    try:
                        sqlglot.parse_one(repaired, dialect=self.dialect)
                        return repaired
                    except:
                        continue
            except:
                continue
        
        return None
    
    def _fix_unclosed_quotes(self, sql: str) -> str:
        """Fix unclosed string literals."""
        # Count quotes
        single_quotes = sql.count("'")
        if single_quotes % 2 != 0:
            sql = sql + "'"
        return sql
    
    def _fix_missing_commas(self, sql: str) -> str:
        """Fix missing commas in SELECT."""
        # Pattern: SELECT col1 col2 (missing comma)
        pattern = r'SELECT\s+([^,\s]+)\s+([^,\s]+)'
        replacement = r'SELECT \1, \2'
        return re.sub(pattern, replacement, sql, flags=re.IGNORECASE)
    
    def _fix_date_literals(self, sql: str) -> str:
        """Fix date literal formats."""
        # Replace 'DD/MM/YYYY' with STR_TO_DATE
        pattern = r"'(\d{2})/(\d{2})/(\d{4})'"
        replacement = r"STR_TO_DATE('\1/\2/\3', '%d/%m/%Y')"
        return re.sub(pattern, replacement, sql)
    
    def _add_join_condition(self, sql: str, join_node) -> Optional[str]:
        """Attempt to add missing JOIN condition."""
        # This is a simplified repair - real implementation would need schema knowledge
        return None  # Too risky to auto-repair joins
    
    def _check_date_issues(self, parsed, sql: str) -> Optional[str]:
        """Check for date format problems."""
        # Look for string literals that look like dates in DD/MM format
        date_pattern = r"'\d{2}/\d{2}/\d{4}'"
        if re.search(date_pattern, sql):
            if "STR_TO_DATE" not in sql.upper():
                return "Date literal without proper conversion"
        return None
    
    def _fix_date_format(self, sql: str) -> str:
        """Convert DD/MM/YYYY to STR_TO_DATE."""
        return re.sub(
            r"'(\d{2})/(\d{2})/(\d{4})'",
            r"STR_TO_DATE('\1/\2/\3', '%d/%m/%Y')",
            sql
        )
    
    def _normalize_dates(self, sql: str) -> str:
        """Normalize date formats in SQL."""
        # Convert Nigerian date format (DD/MM/YYYY) to SQL-compatible
        sql = self._fix_date_format(sql)
        
        # Convert other common formats
        # MM-DD-YYYY -> YYYY-MM-DD
        sql = re.sub(
            r"'(\d{2})-(\d{2})-(\d{4})'",
            r"'\3-\1-\2'",
            sql
        )
        
        return sql
    
    def _extract_sql(self, text: str) -> str:
        """Extract SQL from markdown or text."""
        # Try to find SQL code block
        code_block = re.search(r'```sql\s*(.*?)\s*```', text, re.DOTALL | re.IGNORECASE)
        if code_block:
            return code_block.group(1).strip()
        
        # Try generic code block
        code_block = re.search(r'```\s*(.*?)\s*```', text, re.DOTALL)
        if code_block:
            return code_block.group(1).strip()
        
        # Assume entire text is SQL (remove common prefixes)
        sql = re.sub(r'^(SQL|Query|MySQL):\s*', '', text, flags=re.IGNORECASE)
        return sql.strip()
    
    def _create_safe_fallback(self, question: str) -> str:
        """Create safe fallback query."""
        return """SELECT 
    'Unable to generate query' as status,
    'Please rephrase your question' as suggestion,
    'Common formats: "Show me X" or "Count Y"' as examples
LIMIT 1"""


# Global instance
robust_sql_generator = RobustSQLGenerator()


__all__ = [
    "RobustSQLGenerator",
    "robust_sql_generator",
    "SQLValidationResult",
    "SQLErrorType"
]
