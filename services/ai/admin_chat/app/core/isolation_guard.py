"""
Isolation Guard - SECURITY-CRITICAL
Validates and injects state filters into SQL queries.
Ensures no cross-state data leakage.
"""
import re
from typing import Tuple, Optional
from app.models.state_models import StateConfig


class IsolationGuard:
    """
    Security gate that ensures every SQL query is properly filtered by state.

    Two modes:
    1. verify() - Check if a query already contains proper state filtering
    2. inject() - Add state filter join/where if missing
    3. enforce() - Verify first, inject if needed, verify again

    The canonical join path is:
        JOIN users u ON <table>.user_id = u.id
        JOIN states s ON u.state = s.id
        WHERE s.name LIKE '%<State>%'
    """

    # Pattern to detect state filter in SQL
    STATE_FILTER_PATTERNS = [
        # s.name LIKE '%State%' or states.name LIKE '%State%'
        r"""(?:s|states)\.name\s+LIKE\s+['\"]%[^'\"]+%['\"]""",
        # s.name = 'State' or states.name = 'State'
        r"""(?:s|states)\.name\s*=\s*['\"][^'\"]+['\"]""",
    ]

    # Pattern to detect states table join
    STATES_JOIN_PATTERN = r"""JOIN\s+states\s+(?:AS\s+)?s?\s+ON"""

    # Pattern to detect users table join
    USERS_JOIN_PATTERN = r"""JOIN\s+users\s+(?:AS\s+)?u?\s+ON"""

    # Forbidden patterns that could leak cross-state data
    CROSS_STATE_PATTERNS = [
        r"""(?:s|states)\.name\s+(?:!=|<>)\s""",  # state != X
        r"""(?:s|states)\.name\s+NOT\s+LIKE""",     # state NOT LIKE
        r"""(?:s|states)\.name\s+IN\s*\([^)]*,[^)]*\)""",  # state IN (X, Y) - multiple states
    ]

    def verify(self, sql: str, state: StateConfig) -> Tuple[bool, Optional[str]]:
        """
        Verify that SQL contains proper state filtering.

        Returns:
            (is_valid, error_message)
        """
        if not sql or not isinstance(sql, str):
            return False, "Empty or invalid SQL"

        sql_upper = sql.upper().strip()
        if not sql_upper.startswith("SELECT"):
            return False, "Query must start with SELECT"

        # Check for cross-state leak patterns
        for pattern in self.CROSS_STATE_PATTERNS:
            if re.search(pattern, sql, re.IGNORECASE):
                return False, f"Cross-state filter detected: query may leak data across states"

        # Check for state filter presence
        has_state_filter = False
        for pattern in self.STATE_FILTER_PATTERNS:
            match = re.search(pattern, sql, re.IGNORECASE)
            if match:
                # Verify it references the correct state
                matched_text = match.group(0)
                if state.db_filter.lower() in matched_text.lower():
                    has_state_filter = True
                    break
                else:
                    return False, f"State filter references wrong state (expected '{state.db_filter}')"

        if not has_state_filter:
            return False, f"Missing state filter for '{state.name}'"

        # Verify the JOIN chain exists (states table must be joined)
        has_states_join = bool(re.search(self.STATES_JOIN_PATTERN, sql, re.IGNORECASE))
        if not has_states_join:
            return False, f"State filter found but JOIN states is missing"

        return True, None

    def inject(self, sql: str, state: StateConfig) -> str:
        """
        Inject state filter join + where clause into SQL.
        Adds JOIN users/states and WHERE condition if not present.
        """
        if not sql or not isinstance(sql, str):
            return sql

        # Check if state filter already present and correct
        is_valid, _ = self.verify(sql, state)
        if is_valid:
            return sql

        # Detect if users join exists
        has_users_join = bool(re.search(self.USERS_JOIN_PATTERN, sql, re.IGNORECASE))
        has_states_join = bool(re.search(self.STATES_JOIN_PATTERN, sql, re.IGNORECASE))

        # Find the main table (first table after FROM)
        from_match = re.search(r'FROM\s+(\w+)(?:\s+(?:AS\s+)?(\w+))?', sql, re.IGNORECASE)
        if not from_match:
            return sql

        main_table = from_match.group(1)
        main_alias = from_match.group(2) or main_table
        # Use first letter as alias if the alias is the full table name
        table_ref = main_alias if main_alias != main_table else main_table

        # Build injection parts
        join_clause = ""
        if not has_users_join:
            join_clause += f" JOIN users u ON {table_ref}.user_id = u.id"
        if not has_states_join:
            join_clause += " JOIN states s ON u.state = s.id"

        where_condition = f"s.name LIKE '%{state.db_filter}%'"

        # Inject joins before WHERE/GROUP BY/ORDER BY/LIMIT
        if join_clause:
            # Find position to insert joins (before WHERE, GROUP BY, ORDER BY, LIMIT, or end)
            insert_pattern = r'(\s+(?:WHERE|GROUP\s+BY|ORDER\s+BY|HAVING|LIMIT)\b)'
            insert_match = re.search(insert_pattern, sql, re.IGNORECASE)
            if insert_match:
                insert_pos = insert_match.start()
                sql = sql[:insert_pos] + join_clause + sql[insert_pos:]
            else:
                # Append before semicolon or at end
                sql = sql.rstrip(";").rstrip() + join_clause

        # Inject WHERE condition
        where_match = re.search(r'\bWHERE\b', sql, re.IGNORECASE)
        if where_match:
            # Add to existing WHERE clause
            where_end = where_match.end()
            sql = sql[:where_end] + f" {where_condition} AND" + sql[where_end:]
        else:
            # Find position for new WHERE (after joins, before GROUP BY/ORDER BY/LIMIT)
            clause_pattern = r'(\s+(?:GROUP\s+BY|ORDER\s+BY|HAVING|LIMIT)\b)'
            clause_match = re.search(clause_pattern, sql, re.IGNORECASE)
            if clause_match:
                insert_pos = clause_match.start()
                sql = sql[:insert_pos] + f" WHERE {where_condition}" + sql[insert_pos:]
            else:
                sql = sql.rstrip(";").rstrip() + f" WHERE {where_condition}"

        return sql

    def enforce(self, sql: str, state: StateConfig) -> Tuple[str, bool, Optional[str]]:
        """
        Enforce state isolation: verify, inject if needed, verify again.

        Returns:
            (final_sql, isolation_verified, error_message)
        """
        # First check
        is_valid, error = self.verify(sql, state)
        if is_valid:
            return sql, True, None

        # Try injection
        injected_sql = self.inject(sql, state)

        # Verify after injection
        is_valid, error = self.verify(injected_sql, state)
        if is_valid:
            return injected_sql, True, None

        return injected_sql, False, f"Could not enforce state isolation: {error}"


# Global instance
isolation_guard = IsolationGuard()
