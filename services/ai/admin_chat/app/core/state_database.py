"""
State-isolated database wrapper.
Wraps the existing database_service with isolation guard pre-check on every query.
"""
from typing import List, Dict, Any, Optional
from app.services.database_service import database_service
from app.core.isolation_guard import isolation_guard
from app.models.state_models import StateConfig


class StateDatabaseService:
    """Wraps database_service with mandatory state isolation enforcement"""

    async def execute_query(
        self,
        sql: str,
        state: StateConfig,
        params: Optional[List[Any]] = None,
    ) -> tuple:
        """
        Execute a query with state isolation enforcement.

        Returns:
            (results, final_sql, isolation_verified, error)
        """
        # Enforce isolation
        final_sql, verified, error = isolation_guard.enforce(sql, state)
        if not verified:
            return [], final_sql, False, f"State isolation failed: {error}"

        try:
            results = await database_service.execute_query(final_sql, params)
            return results, final_sql, True, None
        except Exception as e:
            return [], final_sql, True, f"Query execution failed: {str(e)}"

    async def get_schema_info(self, table_name: Optional[str] = None) -> Dict[str, Any]:
        """Delegate to underlying database service"""
        return await database_service.get_schema_info(table_name)


# Global instance
state_database = StateDatabaseService()
