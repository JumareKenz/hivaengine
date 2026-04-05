"""
HIVA Engine API - Python Client Examples

Complete Python client examples for interacting with the HIVA Engine API.
Uses the `requests` library for HTTP requests.

Installation:
    pip install requests python-dotenv

Usage:
    python examples_python.py

Environment Variables:
    HIVA_BASE_URL: API base URL (default: http://localhost:8001)
    HIVA_USERNAME: Admin username
    HIVA_PASSWORD: Admin password
"""

import json
import os
import sys
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv

# Load environment variables
load_dotenv()


class HivaApiClient:
    """HIVA Engine API Client."""
    
    def __init__(self, base_url: str = None, token: str = None):
        """
        Initialize the API client.
        
        Args:
            base_url: API base URL (defaults to HIVA_BASE_URL env var)
            token: JWT access token (can be obtained via login)
        """
        self.base_url = base_url or os.getenv("HIVA_BASE_URL", "http://localhost:8001")
        self.token = token
        self.session = requests.Session()
        
        # Set default headers
        self.session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json"
        })
        
        # Set auth header if token provided
        if self.token:
            self.session.headers.update({
                "Authorization": f"Bearer {self.token}"
            })
    
    def _url(self, path: str) -> str:
        """Build full URL from path."""
        return f"{self.base_url}{path}"
    
    def _handle_response(self, response: requests.Response) -> Dict[str, Any]:
        """Handle API response and errors."""
        try:
            response.raise_for_status()
            return response.json() if response.content else {}
        except requests.exceptions.HTTPError as e:
            error_detail = response.json().get("detail", str(e))
            raise HivaApiError(
                f"API Error {response.status_code}: {error_detail}",
                status_code=response.status_code,
                response=response
            )
    
    # ========================================================================
    # AUTHENTICATION
    # ========================================================================
    
    def admin_login(self, username: str, password: str) -> Dict[str, Any]:
        """
        Authenticate as admin user.
        
        Args:
            username: Admin username
            password: Admin password
            
        Returns:
            Login response with access_token
        """
        response = self.session.post(
            self._url("/api/v1/admin/login"),
            json={"username": username, "password": password}
        )
        result = self._handle_response(response)
        
        # Update session token
        if "access_token" in result:
            self.token = result["access_token"]
            self.session.headers.update({
                "Authorization": f"Bearer {self.token}"
            })
        
        return result
    
    def agency_login(self, email: str, password: str) -> Dict[str, Any]:
        """
        Authenticate as agency user.
        
        Args:
            email: Agency user email
            password: Agency user password
            
        Returns:
            Login response with access_token
        """
        response = self.session.post(
            self._url("/api/v1/agency/auth/login"),
            json={"email": email, "password": password}
        )
        result = self._handle_response(response)
        
        if "access_token" in result:
            self.token = result["access_token"]
            self.session.headers.update({
                "Authorization": f"Bearer {self.token}"
            })
        
        return result
    
    # ========================================================================
    # HEALTH CHECKS
    # ========================================================================
    
    def get_root(self) -> Dict[str, Any]:
        """Get service information."""
        response = self.session.get(self._url("/"))
        return self._handle_response(response)
    
    def health_check(self) -> Dict[str, Any]:
        """Get health status."""
        response = self.session.get(self._url("/health"))
        return self._handle_response(response)
    
    def liveness_probe(self) -> Dict[str, Any]:
        """Kubernetes liveness probe."""
        response = self.session.get(self._url("/health/live"))
        return self._handle_response(response)
    
    def readiness_probe(self) -> Dict[str, Any]:
        """Kubernetes readiness probe."""
        response = self.session.get(self._url("/health/ready"))
        return self._handle_response(response)
    
    def get_metrics(self) -> str:
        """Get Prometheus metrics."""
        response = self.session.get(self._url("/metrics"))
        response.raise_for_status()
        return response.text
    
    # ========================================================================
    # ADMIN CHAT
    # ========================================================================
    
    def admin_query(
        self,
        query: str,
        session_id: Optional[str] = None,
        refine_query: bool = False
    ) -> Dict[str, Any]:
        """
        Execute natural language query against analytics database.
        
        Args:
            query: Natural language question
            session_id: Optional session ID for conversation context
            refine_query: Whether to use conversation history
            
        Returns:
            Query results with data, SQL, visualization, and summary
        """
        payload = {
            "query": query,
            "refine_query": refine_query
        }
        if session_id:
            payload["session_id"] = session_id
            
        response = self.session.post(
            self._url("/api/v1/admin/query"),
            json=payload
        )
        return self._handle_response(response)
    
    def get_admin_schema(self, table_name: Optional[str] = None) -> Dict[str, Any]:
        """
        Get database schema information.
        
        Args:
            table_name: Optional table name to filter
            
        Returns:
            Schema information
        """
        params = {}
        if table_name:
            params["table_name"] = table_name
            
        response = self.session.get(
            self._url("/api/v1/admin/schema"),
            params=params
        )
        return self._handle_response(response)
    
    # ========================================================================
    # AGENCY CONNECTIONS
    # ========================================================================
    
    def list_connections(self) -> List[Dict[str, Any]]:
        """List all database connections for the organization."""
        response = self.session.get(self._url("/api/v1/agency/connections"))
        return self._handle_response(response)
    
    def create_connection(
        self,
        display_name: str,
        host: str,
        port: int,
        database_name: str,
        username: str,
        password: str,
        db_type: str = "mysql",
        ssl_mode: str = "require",
        is_primary: bool = False,
        ssl_ca_cert: Optional[str] = None,
        extra_options: Optional[Dict] = None
    ) -> Dict[str, Any]:
        """
        Create a new database connection.
        
        Args:
            display_name: Human-readable name
            host: Database host
            port: Database port
            database_name: Database name
            username: Database username
            password: Database password
            db_type: Database type (mysql, postgresql, mssql)
            ssl_mode: SSL mode (disable, require, verify-full)
            is_primary: Whether this is the primary connection
            ssl_ca_cert: Optional SSL CA certificate
            extra_options: Optional extra connection parameters
            
        Returns:
            Created connection details
        """
        payload = {
            "display_name": display_name,
            "db_type": db_type,
            "host": host,
            "port": port,
            "database_name": database_name,
            "username": username,
            "password": password,
            "ssl_mode": ssl_mode,
            "is_primary": is_primary
        }
        
        if ssl_ca_cert:
            payload["ssl_ca_cert"] = ssl_ca_cert
        if extra_options:
            payload["extra_options"] = extra_options
            
        response = self.session.post(
            self._url("/api/v1/agency/connections"),
            json=payload
        )
        return self._handle_response(response)
    
    def test_connection(
        self,
        host: str,
        port: int,
        database_name: str,
        username: str,
        password: str,
        db_type: str = "mysql",
        ssl_mode: str = "require"
    ) -> Dict[str, Any]:
        """
        Test database connection without saving.
        
        Returns:
            Test result with success status and latency
        """
        payload = {
            "db_type": db_type,
            "host": host,
            "port": port,
            "database_name": database_name,
            "username": username,
            "password": password,
            "ssl_mode": ssl_mode
        }
        
        response = self.session.post(
            self._url("/api/v1/agency/connections/test"),
            json=payload
        )
        return self._handle_response(response)
    
    def get_connection(self, conn_id: str) -> Dict[str, Any]:
        """Get connection details by ID."""
        response = self.session.get(
            self._url(f"/api/v1/agency/connections/{conn_id}")
        )
        return self._handle_response(response)
    
    def update_connection(
        self,
        conn_id: str,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Update connection fields.
        
        Args:
            conn_id: Connection ID
            **kwargs: Fields to update (display_name, password, ssl_mode, etc.)
        """
        response = self.session.patch(
            self._url(f"/api/v1/agency/connections/{conn_id}"),
            json=kwargs
        )
        return self._handle_response(response)
    
    def delete_connection(self, conn_id: str) -> None:
        """Delete (archive) a connection."""
        response = self.session.delete(
            self._url(f"/api/v1/agency/connections/{conn_id}")
        )
        response.raise_for_status()
    
    def test_existing_connection(self, conn_id: str) -> Dict[str, Any]:
        """Test an existing saved connection."""
        response = self.session.post(
            self._url(f"/api/v1/agency/connections/{conn_id}/test")
        )
        return self._handle_response(response)
    
    def get_schema(self, conn_id: str) -> Dict[str, Any]:
        """Get cached schema for a connection."""
        response = self.session.get(
            self._url(f"/api/v1/agency/connections/{conn_id}/schema")
        )
        return self._handle_response(response)
    
    def refresh_schema(self, conn_id: str) -> Dict[str, Any]:
        """Refresh and cache schema for a connection."""
        response = self.session.post(
            self._url(f"/api/v1/agency/connections/{conn_id}/refresh-schema")
        )
        return self._handle_response(response)
    
    # ========================================================================
    # AGENCY CHAT
    # ========================================================================
    
    def agency_chat_query(
        self,
        query: str,
        connection_id: str,
        session_id: Optional[str] = None,
        narrate: bool = True
    ) -> Dict[str, Any]:
        """
        Execute natural language query against organization database.
        
        Args:
            query: Natural language question
            connection_id: Database connection ID
            session_id: Optional session ID for conversation context
            narrate: Whether to include LLM narrative
            
        Returns:
            Query results with data, SQL, and narrative
        """
        payload = {
            "query": query,
            "connection_id": connection_id,
            "narrate": narrate
        }
        if session_id:
            payload["session_id"] = session_id
            
        response = self.session.post(
            self._url("/api/v1/agency/chat/query"),
            json=payload
        )
        return self._handle_response(response)
    
    # ========================================================================
    # AGENCY INSIGHTS
    # ========================================================================
    
    def generate_insight(
        self,
        insight_type: str,
        connection_id: Optional[str] = None,
        period: Optional[Dict[str, str]] = None,
        dimensions: Optional[List[str]] = None,
        format: str = "narrative"
    ) -> Dict[str, Any]:
        """
        Generate pre-built insight.
        
        Args:
            insight_type: Type of insight (monthly_summary, top_diagnoses, etc.)
            connection_id: Optional connection ID (defaults to primary)
            period: Date range {start: "YYYY-MM-DD", end: "YYYY-MM-DD"}
            dimensions: Optional analysis dimensions
            format: Output format (narrative, table, chart_data)
            
        Returns:
            Generated insight with narrative and metrics
        """
        payload = {
            "insight_type": insight_type,
            "format": format
        }
        if connection_id:
            payload["connection_id"] = connection_id
        if period:
            payload["period"] = period
        if dimensions:
            payload["dimensions"] = dimensions
            
        response = self.session.post(
            self._url("/api/v1/agency/insights/generate"),
            json=payload
        )
        return self._handle_response(response)
    
    # ========================================================================
    # CHATBOT MANAGEMENT
    # ========================================================================
    
    def list_chatbots(
        self,
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        List chatbots for the organization.
        
        Args:
            page: Page number
            page_size: Items per page
            status: Filter by status (draft, active, paused, archived)
        """
        params = {"page": page, "page_size": page_size}
        if status:
            params["status"] = status
            
        response = self.session.get(
            self._url("/api/v1/chatbots"),
            params=params
        )
        return self._handle_response(response)
    
    def create_chatbot(
        self,
        name: str,
        system_prompt: Optional[str] = None,
        welcome_message: Optional[str] = None,
        fallback_message: Optional[str] = None,
        brand_color: Optional[str] = None,
        temperature: float = 0.7,
        min_confidence: float = 0.7,
        enable_citations: bool = True,
        domain_keywords: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        Create a new chatbot.
        
        Args:
            name: Chatbot name
            system_prompt: System instructions
            welcome_message: Initial greeting
            fallback_message: Response when unable to answer
            brand_color: Hex color code (e.g., "#059669")
            temperature: LLM temperature (0-2)
            min_confidence: Minimum confidence threshold
            enable_citations: Whether to include citations
            domain_keywords: Keywords for domain restriction
        """
        payload = {"name": name, "temperature": temperature}
        
        if system_prompt:
            payload["system_prompt"] = system_prompt
        if welcome_message:
            payload["welcome_message"] = welcome_message
        if fallback_message:
            payload["fallback_message"] = fallback_message
        if brand_color:
            payload["brand_color"] = brand_color
        if min_confidence:
            payload["min_confidence"] = min_confidence
        if enable_citations is not None:
            payload["enable_citations"] = enable_citations
        if domain_keywords:
            payload["domain_keywords"] = domain_keywords
            
        response = self.session.post(
            self._url("/api/v1/chatbots"),
            json=payload
        )
        return self._handle_response(response)
    
    def get_chatbot(self, chatbot_id: str) -> Dict[str, Any]:
        """Get chatbot details."""
        response = self.session.get(
            self._url(f"/api/v1/chatbots/{chatbot_id}")
        )
        return self._handle_response(response)
    
    def update_chatbot(self, chatbot_id: str, **kwargs) -> Dict[str, Any]:
        """Update chatbot fields."""
        response = self.session.patch(
            self._url(f"/api/v1/chatbots/{chatbot_id}"),
            json=kwargs
        )
        return self._handle_response(response)
    
    def delete_chatbot(self, chatbot_id: str) -> None:
        """Archive a chatbot."""
        response = self.session.delete(
            self._url(f"/api/v1/chatbots/{chatbot_id}")
        )
        response.raise_for_status()
    
    def activate_chatbot(self, chatbot_id: str) -> Dict[str, Any]:
        """Activate a chatbot."""
        response = self.session.post(
            self._url(f"/api/v1/chatbots/{chatbot_id}/activate")
        )
        return self._handle_response(response)
    
    def pause_chatbot(self, chatbot_id: str) -> Dict[str, Any]:
        """Pause a chatbot."""
        response = self.session.post(
            self._url(f"/api/v1/chatbots/{chatbot_id}/pause")
        )
        return self._handle_response(response)
    
    def archive_chatbot(self, chatbot_id: str) -> Dict[str, Any]:
        """Archive a chatbot."""
        response = self.session.post(
            self._url(f"/api/v1/chatbots/{chatbot_id}/archive")
        )
        return self._handle_response(response)


class HivaApiError(Exception):
    """HIVA API Error."""
    
    def __init__(self, message: str, status_code: int = None, response=None):
        super().__init__(message)
        self.status_code = status_code
        self.response = response


# =============================================================================
# EXAMPLE USAGE
# =============================================================================

def main():
    """Demonstrate API client usage."""
    
    # Initialize client
    client = HivaApiClient()
    
    print("=" * 60)
    print("HIVA Engine API - Python Client Examples")
    print("=" * 60)
    
    # -------------------------------------------------------------------------
    # HEALTH CHECKS
    # -------------------------------------------------------------------------
    print("\n1. Health Checks")
    print("-" * 40)
    
    try:
        root = client.get_root()
        print(f"Service: {root.get('service')}")
        print(f"Version: {root.get('version')}")
        print(f"Status: {root.get('status')}")
    except HivaApiError as e:
        print(f"Error: {e}")
    
    # -------------------------------------------------------------------------
    # AUTHENTICATION
    # -------------------------------------------------------------------------
    print("\n2. Authentication")
    print("-" * 40)
    
    # Use environment credentials or demo credentials
    username = os.getenv("HIVA_USERNAME", "admin")
    password = os.getenv("HIVA_PASSWORD", "demo_password")
    
    try:
        login_result = client.admin_login(username, password)
        print(f"Login successful!")
        print(f"Token type: {login_result.get('token_type')}")
        print(f"Expires in: {login_result.get('expires_in')} seconds")
    except HivaApiError as e:
        print(f"Login failed: {e}")
        print("Note: Using demo mode without authentication")
    
    # -------------------------------------------------------------------------
    # ADMIN CHAT
    # -------------------------------------------------------------------------
    print("\n3. Admin Chat")
    print("-" * 40)
    
    try:
        result = client.admin_query(
            query="How many claims were submitted last month?",
            session_id="demo-session-001"
        )
        print(f"Query successful: {result.get('success')}")
        print(f"SQL: {result.get('sql', 'N/A')[:50]}...")
        print(f"Row count: {result.get('row_count')}")
        print(f"Summary: {result.get('summary', 'N/A')[:100]}...")
    except HivaApiError as e:
        print(f"Error: {e}")
    
    # -------------------------------------------------------------------------
    # AGENCY CONNECTIONS
    # -------------------------------------------------------------------------
    print("\n4. Agency Connections")
    print("-" * 40)
    
    try:
        # Test connection before saving
        test_result = client.test_connection(
            host="demo.db.zamfara.gov.ng",
            port=3306,
            database_name="health_analytics",
            username="demo_user",
            password="demo_pass"
        )
        print(f"Test result: {test_result.get('message')}")
        print(f"Latency: {test_result.get('latency_ms')}ms")
        print(f"Tables: {test_result.get('tables_count')}")
    except HivaApiError as e:
        print(f"Error: {e}")
    
    # -------------------------------------------------------------------------
    # CHATBOT MANAGEMENT
    # -------------------------------------------------------------------------
    print("\n5. Chatbot Management")
    print("-" * 40)
    
    try:
        # List chatbots
        chatbots = client.list_chatbots()
        print(f"Total chatbots: {chatbots.get('total', 0)}")
        
        for bot in chatbots.get('items', [])[:3]:
            print(f"  - {bot['name']} ({bot['status']})")
    except HivaApiError as e:
        print(f"Error: {e}")
    
    print("\n" + "=" * 60)
    print("Examples completed!")
    print("=" * 60)


if __name__ == "__main__":
    main()
