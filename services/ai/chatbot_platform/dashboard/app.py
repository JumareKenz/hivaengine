"""
HIVA Agency Dashboard - Streamlit Frontend
Self-service portal for state health administrators.

Run with: streamlit run dashboard/app.py
"""

import asyncio
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urljoin

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
import streamlit as st
from streamlit_option_menu import option_menu

# Configuration
API_BASE_URL = st.secrets.get("API_URL", "http://localhost:8400/api/v1")
DEFAULT_TIMEOUT = 30

# Page configuration
st.set_page_config(
    page_title="HIVA Agency Dashboard",
    page_icon="🏥",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Custom CSS for health-themed styling
st.markdown("""
<style>
    .main-header {
        font-size: 2rem;
        font-weight: bold;
        color: #059669;
    }
    .sub-header {
        font-size: 1.2rem;
        color: #6b7280;
    }
    .metric-card {
        background-color: #f0fdf4;
        border-radius: 0.5rem;
        padding: 1rem;
        border-left: 4px solid #059669;
    }
    .stProgress > div > div {
        background-color: #059669;
    }
    .upload-box {
        border: 2px dashed #d1d5db;
        border-radius: 0.5rem;
        padding: 2rem;
        text-align: center;
    }
    .chatbot-card {
        background-color: white;
        border: 1px solid #e5e7eb;
        border-radius: 0.5rem;
        padding: 1rem;
        margin-bottom: 1rem;
    }
</style>
""", unsafe_allow_html=True)


# ==========================================
# API Client
# ==========================================

class HIVAAPIClient:
    """Simple API client for HIVA platform."""
    
    def __init__(self, base_url: str, token: Optional[str] = None):
        self.base_url = base_url
        self.token = token
        self.session = requests.Session()
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
    
    def _request(self, method: str, endpoint: str, **kwargs) -> dict:
        """Make API request with error handling."""
        url = urljoin(self.base_url, endpoint)
        try:
            response = self.session.request(
                method, url, timeout=DEFAULT_TIMEOUT, **kwargs
            )
            response.raise_for_status()
            return response.json() if response.content else {}
        except requests.exceptions.RequestException as e:
            st.error(f"API Error: {e}")
            return {}
    
    def login(self, email: str, password: str, state_code: str) -> Optional[dict]:
        """Authenticate and get token."""
        result = self._request("POST", "/agency/auth/login", json={
            "email": email,
            "password": password,
            "state_code": state_code.upper()
        })
        if result:
            self.token = result.get("access_token")
            self.session.headers["Authorization"] = f"Bearer {self.token}"
        return result
    
    def get_chatbots(self, page: int = 1) -> dict:
        return self._request("GET", "/agency/chatbots", params={"page": page})
    
    def create_chatbot(self, data: dict) -> dict:
        return self._request("POST", "/agency/chatbots/create", json=data)
    
    def get_chatbot(self, chatbot_id: str) -> dict:
        return self._request("GET", f"/agency/chatbots/{chatbot_id}")
    
    def upload_document(self, chatbot_id: str, file, metadata: dict) -> dict:
        files = {"file": (file.name, file.getvalue(), file.type)}
        data = {
            "title": metadata.get("title", ""),
            "category": metadata.get("category", "other"),
            "description": metadata.get("description", ""),
        }
        return self._request("POST", f"/agency/chatbots/{chatbot_id}/documents/upload", 
                           files=files, data=data)
    
    def get_document_status(self, document_id: str) -> dict:
        return self._request("GET", f"/agency/documents/{document_id}/status")
    
    def get_documents(self, chatbot_id: str) -> list:
        return self._request("GET", f"/agency/chatbots/{chatbot_id}/documents")
    
    def get_embed_code(self, chatbot_id: str) -> dict:
        return self._request("GET", f"/agency/chatbots/{chatbot_id}/embed-code")
    
    def activate_chatbot(self, chatbot_id: str) -> dict:
        return self._request("POST", f"/agency/chatbots/{chatbot_id}/activate")
    
    def pause_chatbot(self, chatbot_id: str) -> dict:
        return self._request("POST", f"/agency/chatbots/{chatbot_id}/pause")
    
    def get_templates(self) -> dict:
        return self._request("GET", "/agency/templates")


# ==========================================
# Session State Management
# ==========================================

def init_session():
    """Initialize session state."""
    defaults = {
        "authenticated": False,
        "token": None,
        "org_id": None,
        "org_name": None,
        "state_code": None,
        "current_page": "dashboard",
        "api_client": None,
        "selected_chatbot": None,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def login(email: str, password: str, state_code: str):
    """Handle login."""
    client = HIVAAPIClient(API_BASE_URL)
    result = client.login(email, password, state_code)
    
    if result:
        st.session_state.authenticated = True
        st.session_state.token = result["access_token"]
        st.session_state.org_id = result["org_id"]
        st.session_state.org_name = result["org_name"]
        st.session_state.state_code = result["state_code"]
        st.session_state.api_client = client
        st.rerun()
    else:
        st.error("Login failed. Please check your credentials.")


def logout():
    """Handle logout."""
    for key in list(st.session_state.keys()):
        del st.session_state[key]
    st.rerun()


# ==========================================
# UI Components
# ==========================================

def render_login():
    """Render login page."""
    col1, col2, col3 = st.columns([1, 2, 1])
    
    with col2:
        st.markdown("<div class='main-header'>🏥 HIVA Agency Dashboard</div>", 
                   unsafe_allow_html=True)
        st.markdown("<div class='sub-header'>Self-Service Portal for State Health Administrators</div>", 
                   unsafe_allow_html=True)
        
        st.divider()
        
        with st.form("login_form"):
            st.subheader("Sign In")
            
            email = st.text_input("Email", placeholder="admin@ohis.osun.gov.ng")
            password = st.text_input("Password", type="password")
            state_code = st.selectbox(
                "State",
                ["OSUN", "ZAMFARA", "IMO", "KEBBI", "NASARAWA", "NIGER", "KANO", "KADUNA", "BAUCHI"]
            )
            
            submitted = st.form_submit_button("Sign In", use_container_width=True)
            
            if submitted:
                if email and password and state_code:
                    with st.spinner("Signing in..."):
                        login(email, password, state_code)
                else:
                    st.error("Please fill in all fields")
        
        st.divider()
        st.info("Need help? Contact support at support@hiva.ng")


def render_sidebar():
    """Render navigation sidebar."""
    with st.sidebar:
        st.markdown(f"### 🏥 {st.session_state.org_name}")
        st.caption(f"State: {st.session_state.state_code}")
        
        st.divider()
        
        selected = option_menu(
            menu_title="Navigation",
            options=[
                "Dashboard",
                "My Chatbots",
                "Create Chatbot",
                "Documents",
                "Analytics",
                "Settings",
            ],
            icons=[
                "house",
                "robot",
                "plus-circle",
                "file-text",
                "graph-up",
                "gear",
            ],
            menu_icon="cast",
            default_index=0,
        )
        
        st.session_state.current_page = selected.lower().replace(" ", "_")
        
        st.divider()
        
        if st.button("🚪 Sign Out", use_container_width=True):
            logout()


def render_dashboard():
    """Render main dashboard."""
    st.markdown("<div class='main-header'>📊 Dashboard</div>", unsafe_allow_html=True)
    
    client = st.session_state.api_client
    
    # Fetch stats
    chatbots = client.get_chatbots()
    chatbot_list = chatbots.get("items", [])
    
    # Metrics
    col1, col2, col3, col4 = st.columns(4)
    
    with col1:
        st.metric("Active Chatbots", 
                 len([c for c in chatbot_list if c.get("status") == "active"]))
    
    with col2:
        st.metric("Total Chatbots", chatbots.get("total", 0))
    
    with col3:
        # This would come from analytics endpoint
        st.metric("Queries This Month", "12,456")
    
    with col4:
        st.metric("Documents", "87")  # Would need aggregation
    
    st.divider()
    
    # Quick actions
    st.subheader("⚡ Quick Actions")
    
    col1, col2, col3 = st.columns(3)
    
    with col1:
        if st.button("➕ Create Chatbot", use_container_width=True):
            st.session_state.current_page = "create_chatbot"
            st.rerun()
    
    with col2:
        if st.button("📤 Upload Documents", use_container_width=True):
            st.session_state.current_page = "documents"
            st.rerun()
    
    with col3:
        if st.button("📈 View Analytics", use_container_width=True):
            st.session_state.current_page = "analytics"
            st.rerun()
    
    st.divider()
    
    # Recent activity
    st.subheader("📋 Recent Activity")
    
    if chatbot_list:
        recent = sorted(chatbot_list, key=lambda x: x.get("created_at", ""), reverse=True)[:5]
        
        for chatbot in recent:
            with st.container():
                cols = st.columns([3, 2, 2, 1])
                
                with cols[0]:
                    st.write(f"**{chatbot.get('name')}**")
                    st.caption(f"Slug: {chatbot.get('slug')}")
                
                with cols[1]:
                    status = chatbot.get("status", "unknown")
                    status_colors = {
                        "active": "🟢",
                        "draft": "🟡",
                        "paused": "🟠",
                        "archived": "⚪"
                    }
                    st.write(f"{status_colors.get(status, '⚪')} {status.title()}")
                
                with cols[2]:
                    created = chatbot.get("created_at", "")[:10]
                    st.write(created)
                
                with cols[3]:
                    if st.button("View", key=f"view_{chatbot.get('id')}"):
                        st.session_state.selected_chatbot = chatbot
                        st.session_state.current_page = "my_chatbots"
                        st.rerun()
    else:
        st.info("No chatbots yet. Create your first chatbot to get started!")


def render_chatbot_list():
    """Render list of chatbots."""
    st.markdown("<div class='main-header'>🤖 My Chatbots</div>", unsafe_allow_html=True)
    
    client = st.session_state.api_client
    chatbots = client.get_chatbots()
    
    if not chatbots.get("items"):
        st.info("No chatbots yet. Create one to get started!")
        if st.button("Create Chatbot"):
            st.session_state.current_page = "create_chatbot"
            st.rerun()
        return
    
    for chatbot in chatbots.get("items", []):
        with st.container():
            st.markdown("<div class='chatbot-card'>", unsafe_allow_html=True)
            
            col1, col2, col3 = st.columns([3, 2, 1])
            
            with col1:
                st.subheader(chatbot.get("name"))
                st.caption(f"Slug: `{chatbot.get('slug')}`")
                
                status = chatbot.get("status", "unknown")
                status_colors = {"active": "green", "draft": "orange", 
                               "paused": "red", "archived": "gray"}
                st.badge(status.upper(), color=status_colors.get(status, "gray"))
            
            with col2:
                if chatbot.get("system_prompt"):
                    st.caption("System Prompt:")
                    st.code(chatbot.get("system_prompt")[:100] + "...")
            
            with col3:
                if st.button("⚙️ Manage", key=f"manage_{chatbot.get('id')}"):
                    st.session_state.selected_chatbot = chatbot
                    st.rerun()
                
                if chatbot.get("status") == "draft":
                    if st.button("🚀 Activate", key=f"activate_{chatbot.get('id')}"):
                        with st.spinner("Activating..."):
                            result = client.activate_chatbot(chatbot.get("id"))
                            if result:
                                st.success("Activated!")
                                st.rerun()
                
                if chatbot.get("status") == "active":
                    if st.button("⏸️ Pause", key=f"pause_{chatbot.get('id')}"):
                        with st.spinner("Pausing..."):
                            result = client.pause_chatbot(chatbot.get("id"))
                            if result:
                                st.success("Paused!")
                                st.rerun()
                
                if st.button("🔗 Embed Code", key=f"embed_{chatbot.get('id')}"):
                    show_embed_modal(chatbot.get("id"))
            
            st.markdown("</div>", unsafe_allow_html=True)


def render_create_chatbot():
    """Render chatbot creation form."""
    st.markdown("<div class='main-header'>➕ Create New Chatbot</div>", unsafe_allow_html=True)
    
    client = st.session_state.api_client
    
    with st.form("create_chatbot_form"):
        name = st.text_input(
            "Chatbot Name",
            placeholder="e.g., OHIS Benefits Assistant",
            help="This will be displayed to users"
        )
        
        col1, col2 = st.columns(2)
        
        with col1:
            templates = client.get_templates()
            template_options = {t["name"]: t["id"] for t in templates.get("templates", [])}
            selected_template = st.selectbox(
                "Template",
                options=list(template_options.keys()),
                help="Start from a template or blank"
            )
        
        with col2:
            brand_color = st.color_picker("Brand Color", value="#2563eb")
        
        with st.expander("Persona Configuration"):
            system_prompt = st.text_area(
                "System Prompt",
                placeholder="You are a helpful assistant for...",
                help="Defines how the chatbot behaves"
            )
            
            welcome_message = st.text_input(
                "Welcome Message",
                value="Hello! How can I help you today?"
            )
            
            fallback_message = st.text_input(
                "Fallback Message",
                value="I don't have information about that. Please contact support."
            )
        
        with st.expander("RAG Configuration"):
            col1, col2 = st.columns(2)
            
            with col1:
                temperature = st.slider("Temperature", 0.0, 1.0, 0.1,
                                      help="Higher = more creative, Lower = more factual")
                top_k = st.slider("Top K Documents", 1, 20, 7,
                                help="Number of documents to retrieve")
            
            with col2:
                min_confidence = st.slider("Min Confidence", 0.0, 1.0, 0.5,
                                         help="Minimum relevance score")
                enable_citations = st.checkbox("Enable Citations", value=True)
                strict_domain = st.checkbox("Strict Domain", value=True)
        
        submitted = st.form_submit_button("Create Chatbot", use_container_width=True)
        
        if submitted:
            if not name:
                st.error("Please provide a chatbot name")
            else:
                data = {
                    "name": name,
                    "template": template_options.get(selected_template, "blank"),
                    "persona": {
                        "system_prompt": system_prompt or None,
                        "welcome_message": welcome_message,
                        "fallback_message": fallback_message,
                        "brand_color": brand_color,
                    },
                    "rag_config": {
                        "temperature": temperature,
                        "top_k": top_k,
                        "min_confidence": min_confidence,
                        "enable_citations": enable_citations,
                        "strict_domain": strict_domain,
                    }
                }
                
                with st.spinner("Creating chatbot..."):
                    result = client.create_chatbot(data)
                    
                    if result:
                        st.success(f"Chatbot created! Slug: {result.get('slug')}")
                        st.info(f"Direct link: {result.get('direct_link')}")
                        st.balloons()


def render_documents():
    """Render document management."""
    st.markdown("<div class='main-header'>📁 Documents</div>", unsafe_allow_html=True)
    
    client = st.session_state.api_client
    
    # Select chatbot
    chatbots = client.get_chatbots()
    chatbot_options = {c["name"]: c["id"] for c in chatbots.get("items", [])}
    
    if not chatbot_options:
        st.warning("Create a chatbot first to upload documents")
        return
    
    selected_chatbot_name = st.selectbox("Select Chatbot", options=list(chatbot_options.keys()))
    selected_chatbot_id = chatbot_options[selected_chatbot_name]
    
    # Upload section
    st.subheader("📤 Upload New Document")
    
    with st.container():
        uploaded_file = st.file_uploader(
            "Choose a file",
            type=["pdf", "docx", "txt", "md"],
            help="Maximum file size: 50MB. PII scanning enabled."
        )
        
        if uploaded_file:
            col1, col2 = st.columns(2)
            
            with col1:
                title = st.text_input("Document Title", value=uploaded_file.name)
            
            with col2:
                category = st.selectbox(
                    "Category",
                    ["policy", "faq", "form", "guideline", "report", "other"]
                )
            
            description = st.text_area("Description (optional)")
            
            if st.button("Upload Document", type="primary"):
                with st.spinner("Uploading and processing..."):
                    result = client.upload_document(
                        selected_chatbot_id,
                        uploaded_file,
                        {"title": title, "category": category, "description": description}
                    )
                    
                    if result:
                        st.success(f"Document uploaded! Job ID: {result.get('job_id')}")
                        st.info(f"Estimated processing time: {result.get('estimated_time_seconds')} seconds")
    
    st.divider()
    
    # Document list
    st.subheader("📋 Document List")
    
    documents = client.get_documents(selected_chatbot_id)
    
    if documents:
        df = pd.DataFrame(documents)
        df["status"] = df["status"].str.title()
        
        # Add progress bar visualization
        def render_progress(row):
            return st.progress(row["progress_percent"] / 100)
        
        st.dataframe(
            df[["filename", "status", "chunk_count", "created_at"]],
            use_container_width=True,
            hide_index=True
        )
    else:
        st.info("No documents uploaded yet")


def render_analytics():
    """Render analytics dashboard."""
    st.markdown("<div class='main-header'>📈 Analytics</div>", unsafe_allow_html=True)
    
    # Date range selector
    col1, col2 = st.columns([1, 3])
    
    with col1:
        date_range = st.selectbox(
            "Date Range",
            ["Last 7 Days", "Last 30 Days", "Last 90 Days", "Custom"]
        )
    
    # Sample analytics (would be fetched from API)
    st.subheader("Usage Overview")
    
    # Create sample data
    dates = pd.date_range(end=datetime.now(), periods=30, freq="D")
    queries = [100 + i * 2 + (i % 7) * 20 for i in range(30)]
    
    df = pd.DataFrame({"Date": dates, "Queries": queries})
    
    fig = px.line(df, x="Date", y="Queries", title="Daily Query Volume")
    st.plotly_chart(fig, use_container_width=True)
    
    col1, col2 = st.columns(2)
    
    with col1:
        st.subheader("Top Queries")
        top_queries = pd.DataFrame({
            "Query": ["What is covered?", "How to enroll?", "Premium cost?", "Hospital list?", "Claims process?"],
            "Count": [450, 320, 280, 190, 150]
        })
        st.bar_chart(top_queries.set_index("Query"))
    
    with col2:
        st.subheader("Satisfaction Score")
        fig = go.Figure(go.Indicator(
            mode="gauge+number",
            value=4.2,
            title={"text": "Average Rating"},
            gauge={"axis": {"range": [0, 5]}, "bar": {"color": "green"}}
        ))
        st.plotly_chart(fig, use_container_width=True)


def render_settings():
    """Render settings page."""
    st.markdown("<div class='main-header'>⚙️ Settings</div>", unsafe_allow_html=True)
    
    st.subheader("Organization Profile")
    
    col1, col2 = st.columns(2)
    
    with col1:
        st.text_input("Organization Name", value=st.session_state.org_name, disabled=True)
        st.text_input("State Code", value=st.session_state.state_code, disabled=True)
    
    with col2:
        st.text_input("Organization ID", value=st.session_state.org_id, disabled=True)
    
    st.divider()
    
    st.subheader("API Credentials")
    
    st.code(f"""
# Your API Token
Authorization: Bearer {st.session_state.token[:20]}...

# Example API Call
curl -X GET https://api.hiva.chat/api/v1/agency/chatbots \\
  -H "Authorization: Bearer {st.session_state.token[:10]}..."
    """)
    
    st.divider()
    
    st.subheader("Danger Zone")
    
    with st.expander("Delete Account"):
        st.warning("This action cannot be undone. All chatbots and data will be permanently deleted.")
        st.button("Request Account Deletion", type="secondary")


def show_embed_modal(chatbot_id: str):
    """Show embed code modal."""
    client = st.session_state.api_client
    embed_data = client.get_embed_code(chatbot_id)
    
    if embed_data:
        st.subheader("🔗 Embed Code")
        
        tab1, tab2, tab3 = st.tabs(["Script Tag", "Iframe", "Direct Link"])
        
        with tab1:
            st.code(embed_data.get("script_tag"), language="html")
            if st.button("📋 Copy Script"):
                st.success("Copied!")
        
        with tab2:
            st.code(embed_data.get("iframe_url"), language="html")
        
        with tab3:
            st.code(embed_data.get("direct_link"))


# ==========================================
# Main App
# ==========================================

def main():
    """Main application entry point."""
    init_session()
    
    if not st.session_state.authenticated:
        render_login()
    else:
        render_sidebar()
        
        page = st.session_state.current_page
        
        if page == "dashboard":
            render_dashboard()
        elif page == "my_chatbots":
            render_chatbot_list()
        elif page == "create_chatbot":
            render_create_chatbot()
        elif page == "documents":
            render_documents()
        elif page == "analytics":
            render_analytics()
        elif page == "settings":
            render_settings()
        else:
            render_dashboard()


if __name__ == "__main__":
    main()
