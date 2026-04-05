/**
 * HIVA Engine API - JavaScript/Node.js Client Examples
 * 
 * Complete JavaScript client examples for interacting with the HIVA Engine API.
 * Uses the native `fetch` API (works in modern browsers and Node.js 18+).
 * 
 * For Node.js < 18, install node-fetch:
 *   npm install node-fetch
 * 
 * Usage:
 *   node examples_javascript.js
 * 
 * Environment Variables:
 *   HIVA_BASE_URL: API base URL (default: http://localhost:8001)
 *   HIVA_TOKEN: JWT access token
 */

// For Node.js < 18, uncomment the following line:
// const fetch = require('node-fetch');

class HivaApiClient {
    /**
     * Create an API client instance
     * @param {string} baseUrl - API base URL
     * @param {string} token - JWT access token
     */
    constructor(baseUrl = null, token = null) {
        this.baseUrl = baseUrl || process.env.HIVA_BASE_URL || 'http://localhost:8001';
        this.token = token || process.env.HIVA_TOKEN || null;
    }

    /**
     * Get headers for API requests
     * @returns {Object} Headers object
     */
    _getHeaders() {
        const headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        };
        
        if (this.token) {
            headers['Authorization'] = `Bearer ${this.token}`;
        }
        
        return headers;
    }

    /**
     * Make an API request
     * @param {string} method - HTTP method
     * @param {string} path - API path
     * @param {Object} body - Request body (for POST, PATCH, etc.)
     * @param {Object} params - Query parameters
     * @returns {Promise<Object>} Response data
     */
    async _request(method, path, body = null, params = null) {
        let url = `${this.baseUrl}${path}`;
        
        // Add query parameters
        if (params) {
            const searchParams = new URLSearchParams(params);
            url += `?${searchParams.toString()}`;
        }
        
        const options = {
            method: method,
            headers: this._getHeaders()
        };
        
        if (body) {
            options.body = JSON.stringify(body);
        }
        
        const response = await fetch(url, options);
        
        // Handle errors
        if (!response.ok) {
            const error = await response.json().catch(() => ({
                detail: `HTTP ${response.status}: ${response.statusText}`
            }));
            throw new HivaApiError(
                error.detail || `HTTP ${response.status}`,
                response.status,
                error
            );
        }
        
        // Return empty object for 204 No Content
        if (response.status === 204) {
            return {};
        }
        
        return response.json();
    }

    // ========================================================================
    // AUTHENTICATION
    // ========================================================================

    /**
     * Admin login
     * @param {string} username - Admin username
     * @param {string} password - Admin password
     * @returns {Promise<Object>} Login response with token
     */
    async adminLogin(username, password) {
        const result = await this._request('POST', '/api/v1/admin/login', {
            username,
            password
        });
        
        // Update token
        if (result.access_token) {
            this.token = result.access_token;
        }
        
        return result;
    }

    /**
     * Agency login
     * @param {string} email - Agency user email
     * @param {string} password - Agency user password
     * @returns {Promise<Object>} Login response with token
     */
    async agencyLogin(email, password) {
        const result = await this._request('POST', '/api/v1/agency/auth/login', {
            email,
            password
        });
        
        if (result.access_token) {
            this.token = result.access_token;
        }
        
        return result;
    }

    // ========================================================================
    // HEALTH CHECKS
    // ========================================================================

    /**
     * Get root endpoint info
     * @returns {Promise<Object>} Service information
     */
    async getRoot() {
        return this._request('GET', '/');
    }

    /**
     * Health check
     * @returns {Promise<Object>} Health status
     */
    async healthCheck() {
        return this._request('GET', '/health');
    }

    /**
     * Liveness probe (Kubernetes)
     * @returns {Promise<Object>} Liveness status
     */
    async livenessProbe() {
        return this._request('GET', '/health/live');
    }

    /**
     * Readiness probe (Kubernetes)
     * @returns {Promise<Object>} Readiness status
     */
    async readinessProbe() {
        return this._request('GET', '/health/ready');
    }

    /**
     * Get Prometheus metrics
     * @returns {Promise<string>} Metrics text
     */
    async getMetrics() {
        const url = `${this.baseUrl}/metrics`;
        const response = await fetch(url);
        return response.text();
    }

    // ========================================================================
    // ADMIN CHAT
    // ========================================================================

    /**
     * Execute natural language query (admin)
     * @param {string} query - Natural language question
     * @param {string} sessionId - Optional session ID
     * @param {boolean} refineQuery - Use conversation history
     * @returns {Promise<Object>} Query results
     */
    async adminQuery(query, sessionId = null, refineQuery = false) {
        const body = {
            query,
            refine_query: refineQuery
        };
        
        if (sessionId) {
            body.session_id = sessionId;
        }
        
        return this._request('POST', '/api/v1/admin/query', body);
    }

    /**
     * Get admin database schema
     * @param {string} tableName - Optional table name filter
     * @returns {Promise<Object>} Schema information
     */
    async getAdminSchema(tableName = null) {
        const params = tableName ? { table_name: tableName } : null;
        return this._request('GET', '/api/v1/admin/schema', null, params);
    }

    // ========================================================================
    // AGENCY CONNECTIONS
    // ========================================================================

    /**
     * List all database connections
     * @returns {Promise<Array>} List of connections
     */
    async listConnections() {
        return this._request('GET', '/api/v1/agency/connections');
    }

    /**
     * Create a new database connection
     * @param {Object} connection - Connection details
     * @returns {Promise<Object>} Created connection
     */
    async createConnection({
        displayName,
        host,
        port,
        databaseName,
        username,
        password,
        dbType = 'mysql',
        sslMode = 'require',
        isPrimary = false,
        sslCaCert = null,
        extraOptions = null
    }) {
        const body = {
            display_name: displayName,
            db_type: dbType,
            host,
            port,
            database_name: databaseName,
            username,
            password,
            ssl_mode: sslMode,
            is_primary: isPrimary
        };
        
        if (sslCaCert) body.ssl_ca_cert = sslCaCert;
        if (extraOptions) body.extra_options = extraOptions;
        
        return this._request('POST', '/api/v1/agency/connections', body);
    }

    /**
     * Test connection before saving
     * @param {Object} connection - Connection details
     * @returns {Promise<Object>} Test result
     */
    async testConnection({
        host,
        port,
        databaseName,
        username,
        password,
        dbType = 'mysql',
        sslMode = 'require'
    }) {
        return this._request('POST', '/api/v1/agency/connections/test', {
            db_type: dbType,
            host,
            port,
            database_name: databaseName,
            username,
            password,
            ssl_mode: sslMode
        });
    }

    /**
     * Get connection by ID
     * @param {string} connId - Connection ID
     * @returns {Promise<Object>} Connection details
     */
    async getConnection(connId) {
        return this._request('GET', `/api/v1/agency/connections/${connId}`);
    }

    /**
     * Update connection
     * @param {string} connId - Connection ID
     * @param {Object} updates - Fields to update
     * @returns {Promise<Object>} Updated connection
     */
    async updateConnection(connId, updates) {
        return this._request('PATCH', `/api/v1/agency/connections/${connId}`, updates);
    }

    /**
     * Delete connection
     * @param {string} connId - Connection ID
     * @returns {Promise<void>}
     */
    async deleteConnection(connId) {
        return this._request('DELETE', `/api/v1/agency/connections/${connId}`);
    }

    /**
     * Test existing connection
     * @param {string} connId - Connection ID
     * @returns {Promise<Object>} Test result
     */
    async testExistingConnection(connId) {
        return this._request('POST', `/api/v1/agency/connections/${connId}/test`);
    }

    /**
     * Get cached schema
     * @param {string} connId - Connection ID
     * @returns {Promise<Object>} Schema information
     */
    async getSchema(connId) {
        return this._request('GET', `/api/v1/agency/connections/${connId}/schema`);
    }

    /**
     * Refresh schema cache
     * @param {string} connId - Connection ID
     * @returns {Promise<Object>} Fresh schema
     */
    async refreshSchema(connId) {
        return this._request('POST', `/api/v1/agency/connections/${connId}/refresh-schema`);
    }

    // ========================================================================
    // AGENCY CHAT
    // ========================================================================

    /**
     * Execute natural language query against org database
     * @param {string} query - Natural language question
     * @param {string} connectionId - Database connection ID
     * @param {string} sessionId - Optional session ID
     * @param {boolean} narrate - Include LLM narrative
     * @returns {Promise<Object>} Query results
     */
    async agencyChatQuery(query, connectionId, sessionId = null, narrate = true) {
        const body = {
            query,
            connection_id: connectionId,
            narrate
        };
        
        if (sessionId) {
            body.session_id = sessionId;
        }
        
        return this._request('POST', '/api/v1/agency/chat/query', body);
    }

    // ========================================================================
    // AGENCY INSIGHTS
    // ========================================================================

    /**
     * Generate pre-built insight
     * @param {string} insightType - Type of insight
     * @param {string} connectionId - Connection ID (optional)
     * @param {Object} period - Date range {start, end}
     * @param {Array} dimensions - Analysis dimensions
     * @param {string} format - Output format
     * @returns {Promise<Object>} Generated insight
     */
    async generateInsight(
        insightType,
        connectionId = null,
        period = null,
        dimensions = null,
        format = 'narrative'
    ) {
        const body = {
            insight_type: insightType,
            format
        };
        
        if (connectionId) body.connection_id = connectionId;
        if (period) body.period = period;
        if (dimensions) body.dimensions = dimensions;
        
        return this._request('POST', '/api/v1/agency/insights/generate', body);
    }

    // ========================================================================
    // CHATBOT MANAGEMENT
    // ========================================================================

    /**
     * List chatbots
     * @param {number} page - Page number
     * @param {number} pageSize - Items per page
     * @param {string} status - Filter by status
     * @returns {Promise<Object>} Paginated chatbots
     */
    async listChatbots(page = 1, pageSize = 20, status = null) {
        const params = { page, page_size: pageSize };
        if (status) params.status = status;
        
        return this._request('GET', '/api/v1/chatbots', null, params);
    }

    /**
     * Create chatbot
     * @param {Object} chatbot - Chatbot details
     * @returns {Promise<Object>} Created chatbot
     */
    async createChatbot({
        name,
        systemPrompt = null,
        welcomeMessage = null,
        fallbackMessage = null,
        brandColor = null,
        temperature = 0.7,
        minConfidence = 0.7,
        enableCitations = true,
        domainKeywords = null
    }) {
        const body = { name, temperature };
        
        if (systemPrompt) body.system_prompt = systemPrompt;
        if (welcomeMessage) body.welcome_message = welcomeMessage;
        if (fallbackMessage) body.fallback_message = fallbackMessage;
        if (brandColor) body.brand_color = brandColor;
        if (minConfidence) body.min_confidence = minConfidence;
        if (enableCitations !== undefined) body.enable_citations = enableCitations;
        if (domainKeywords) body.domain_keywords = domainKeywords;
        
        return this._request('POST', '/api/v1/chatbots', body);
    }

    /**
     * Get chatbot by ID
     * @param {string} chatbotId - Chatbot ID
     * @returns {Promise<Object>} Chatbot details
     */
    async getChatbot(chatbotId) {
        return this._request('GET', `/api/v1/chatbots/${chatbotId}`);
    }

    /**
     * Update chatbot
     * @param {string} chatbotId - Chatbot ID
     * @param {Object} updates - Fields to update
     * @returns {Promise<Object>} Updated chatbot
     */
    async updateChatbot(chatbotId, updates) {
        return this._request('PATCH', `/api/v1/chatbots/${chatbotId}`, updates);
    }

    /**
     * Delete (archive) chatbot
     * @param {string} chatbotId - Chatbot ID
     * @returns {Promise<void>}
     */
    async deleteChatbot(chatbotId) {
        return this._request('DELETE', `/api/v1/chatbots/${chatbotId}`);
    }

    /**
     * Activate chatbot
     * @param {string} chatbotId - Chatbot ID
     * @returns {Promise<Object>} Activated chatbot
     */
    async activateChatbot(chatbotId) {
        return this._request('POST', `/api/v1/chatbots/${chatbotId}/activate`);
    }

    /**
     * Pause chatbot
     * @param {string} chatbotId - Chatbot ID
     * @returns {Promise<Object>} Paused chatbot
     */
    async pauseChatbot(chatbotId) {
        return this._request('POST', `/api/v1/chatbots/${chatbotId}/pause`);
    }

    /**
     * Archive chatbot
     * @param {string} chatbotId - Chatbot ID
     * @returns {Promise<Object>} Archived chatbot
     */
    async archiveChatbot(chatbotId) {
        return this._request('POST', `/api/v1/chatbots/${chatbotId}/archive`);
    }
}

/**
 * Custom API Error class
 */
class HivaApiError extends Error {
    constructor(message, statusCode, response) {
        super(message);
        this.name = 'HivaApiError';
        this.statusCode = statusCode;
        this.response = response;
    }
}

// =============================================================================
// EXAMPLE USAGE
// =============================================================================

async function main() {
    console.log('='.repeat(60));
    console.log('HIVA Engine API - JavaScript Client Examples');
    console.log('='.repeat(60));
    
    // Initialize client
    const client = new HivaApiClient();
    
    // -------------------------------------------------------------------------
    // HEALTH CHECKS
    // -------------------------------------------------------------------------
    console.log('\n1. Health Checks');
    console.log('-'.repeat(40));
    
    try {
        const root = await client.getRoot();
        console.log(`Service: ${root.service}`);
        console.log(`Version: ${root.version}`);
        console.log(`Status: ${root.status}`);
    } catch (error) {
        console.error('Error:', error.message);
    }
    
    // -------------------------------------------------------------------------
    // AUTHENTICATION
    // -------------------------------------------------------------------------
    console.log('\n2. Authentication');
    console.log('-'.repeat(40));
    
    try {
        const username = process.env.HIVA_USERNAME || 'admin';
        const password = process.env.HIVA_PASSWORD || 'demo_password';
        
        const loginResult = await client.adminLogin(username, password);
        console.log('Login successful!');
        console.log(`Token type: ${loginResult.token_type}`);
        console.log(`Expires in: ${loginResult.expires_in} seconds`);
    } catch (error) {
        console.log('Login failed:', error.message);
        console.log('Note: Using demo mode without authentication');
    }
    
    // -------------------------------------------------------------------------
    // ADMIN CHAT
    // -------------------------------------------------------------------------
    console.log('\n3. Admin Chat');
    console.log('-'.repeat(40));
    
    try {
        const result = await client.adminQuery(
            'How many claims were submitted last month?',
            'demo-session-001'
        );
        console.log(`Query successful: ${result.success}`);
        console.log(`Row count: ${result.row_count}`);
        console.log(`Summary: ${result.summary?.substring(0, 100)}...`);
    } catch (error) {
        console.error('Error:', error.message);
    }
    
    // -------------------------------------------------------------------------
    // AGENCY CONNECTIONS
    // -------------------------------------------------------------------------
    console.log('\n4. Agency Connections');
    console.log('-'.repeat(40));
    
    try {
        const testResult = await client.testConnection({
            host: 'demo.db.zamfara.gov.ng',
            port: 3306,
            databaseName: 'health_analytics',
            username: 'demo_user',
            password: 'demo_pass'
        });
        console.log(`Test result: ${testResult.message}`);
        console.log(`Latency: ${testResult.latency_ms}ms`);
    } catch (error) {
        console.error('Error:', error.message);
    }
    
    // -------------------------------------------------------------------------
    // CHATBOT MANAGEMENT
    // -------------------------------------------------------------------------
    console.log('\n5. Chatbot Management');
    console.log('-'.repeat(40));
    
    try {
        const chatbots = await client.listChatbots(1, 20);
        console.log(`Total chatbots: ${chatbots.total}`);
        
        for (const bot of chatbots.items.slice(0, 3)) {
            console.log(`  - ${bot.name} (${bot.status})`);
        }
    } catch (error) {
        console.error('Error:', error.message);
    }
    
    console.log('\n' + '='.repeat(60));
    console.log('Examples completed!');
    console.log('='.repeat(60));
}

// Run examples if this file is executed directly
if (require.main === module) {
    main().catch(console.error);
}

// Export for use as a module
module.exports = { HivaApiClient, HivaApiError };
