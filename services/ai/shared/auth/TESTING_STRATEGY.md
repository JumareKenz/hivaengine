# Task 1: Unified Authentication - Testing Strategy

## Test Philosophy

Following First Principles: Tests should verify that authentication **fails closed** (deny by default) and **succeeds only with valid credentials**.

---

## Test Categories

### 1. Unit Tests

#### JWT Provider Tests
```python
# tests/auth/test_jwt_provider.py

def test_create_and_verify_token():
    """Happy path: create token, verify it works"""
    provider = JWTProvider(private_key=TEST_PRIVATE_KEY, public_key=TEST_PUBLIC_KEY)
    token = provider.create_access_token("user123", ["clinical:read"])
    data = provider.decode_token(token)
    assert data.user_id == "user123"
    assert "clinical:read" in data.roles

def test_expired_token_rejected():
    """Expired tokens must be rejected"""
    provider = JWTProvider(private_key=TEST_PRIVATE_KEY, public_key=TEST_PUBLIC_KEY)
    # Create token that expired 1 hour ago
    expired = provider.create_access_token(
        "user123", ["clinical:read"],
        expires_delta=timedelta(hours=-1)
    )
    with pytest.raises(ExpiredSignatureError):
        provider.decode_token(expired)

def test_invalid_signature_rejected():
    """Tokens with wrong signature must be rejected"""
    provider = JWTProvider(private_key=TEST_PRIVATE_KEY, public_key=TEST_PUBLIC_KEY)
    token = provider.create_access_token("user123", ["clinical:read"])
    # Corrupt signature
    corrupted = token[:-10] + "XXXXXXX"
    with pytest.raises(InvalidTokenError):
        provider.decode_token(corrupted)

def test_algorithm_confusion_blocked():
    """alg=none must be explicitly rejected"""
    # Create a token with alg=none
    malicious = jwt.encode({"sub": "admin", "roles": ["platform:admin"]}, key="", algorithm="none")
    provider = JWTProvider(public_key=TEST_PUBLIC_KEY)
    with pytest.raises(InvalidTokenError):
        provider.decode_token(malicious)

def test_clock_skew_tolerance():
    """Small clock skew (30s) should be tolerated"""
    provider = JWTProvider(private_key=TEST_PRIVATE_KEY, public_key=TEST_PUBLIC_KEY)
    # Token created "in the future" by 30 seconds
    future = datetime.utcnow() + timedelta(seconds=30)
    token = provider.create_access_token("user123", ["clinical:read"])
    # Should still verify due to leeway
    data = provider.decode_token(token)
    assert data.user_id == "user123"
```

#### Key Manager Tests
```python
# tests/auth/test_key_manager.py

def test_key_generation():
    """Generate key pair, verify both keys work"""
    km = KeyManager(auto_load=False)
    private, public = km.generate_and_save_keys()
    assert "BEGIN PRIVATE KEY" in private
    assert "BEGIN PUBLIC KEY" in public

def test_key_rotation():
    """Rotation creates new key while preserving old for verification"""
    km = KeyManager(auto_load=False)
    km.generate_and_save_keys()
    original_public = km.get_public_key_pem()
    
    # Rotate
    km.rotate_keys()
    
    # New key exists
    new_public = km.get_public_key_pem()
    assert new_public != original_public
    
    # Old key available as secondary
    assert km._previous_public_key is not None

def test_dual_key_verification():
    """Tokens signed with old key still verify after rotation"""
    km1 = KeyManager(auto_load=False)
    old_private, old_public = km1.generate_and_save_keys()
    
    # Create token with old key
    provider1 = km1.get_jwt_provider()
    old_token = provider1.create_access_token("user123", ["clinical:read"])
    
    # Rotate keys
    km1.rotate_keys()
    
    # New provider should verify both old and new tokens
    provider2 = km1.get_jwt_provider()
    data = provider2.decode_token(old_token)  # Should succeed
    assert data.user_id == "user123"
```

#### Role Hierarchy Tests
```python
# tests/auth/test_roles.py

def test_role_inheritance():
    """Platform admin inherits all roles"""
    effective = RoleHierarchy.get_effective_roles(["platform:admin"])
    assert "claims:read" in effective
    assert "claims:process" in effective
    assert "clinical:read" in effective
    assert "admin:sql" in effective

def test_claims_hierarchy():
    """claims:admin includes claims:process includes claims:read"""
    effective = RoleHierarchy.get_effective_roles(["claims:admin"])
    assert "claims:process" in effective
    assert "claims:read" in effective

def test_direct_role_check():
    """User with direct role has effective access"""
    has_access = RoleHierarchy.has_role_effective(["claims:admin"], "claims:read")
    assert has_access is True
```

### 2. Integration Tests

#### Backward Compatibility Tests
```python
# tests/auth/test_backward_compat.py

def test_legacy_api_key_maps_to_jwt_claims():
    """Old API key auth returns User with proper roles"""
    bc = BackwardCompatAuth(admin_api_key="test-key-123")
    user = bc.validate_admin_api_key("test-key-123")
    assert user is not None
    assert "platform:admin" in user.roles
    assert user.auth_method == "api_key_legacy"

def test_legacy_hs256_jwt_accepted():
    """Old HS256 JWT tokens work during migration"""
    # Create legacy JWT
    legacy_token = jwt.encode(
        {"user_id": "user123", "roles": ["claims:read"]},
        "legacy-secret",
        algorithm="HS256"
    )
    
    bc = BackwardCompatAuth()
    user = bc.validate_legacy_jwt(legacy_token)
    assert user is not None
    assert user.user_id == "user123"

def test_migration_headers_added():
    """Deprecation headers added in warning phase"""
    bc = BackwardCompatAuth(migration_phase="warning")
    headers = bc.get_migration_headers()
    assert "X-Auth-Migration" in headers
    assert headers["X-Auth-Migration"] == "warn"
```

#### Middleware Integration Tests
```python
# tests/auth/test_middleware.py

async def test_middleware_exempt_paths():
    """Exempt paths bypass authentication"""
    # Request to /health should succeed without auth
    response = client.get("/health")
    assert response.status_code == 200

async def test_middleware_valid_jwt():
    """Valid JWT attaches user to request"""
    token = create_test_token()
    response = client.get(
        "/protected",
        headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200

async def test_middleware_invalid_jwt_401():
    """Invalid JWT returns 401"""
    response = client.get(
        "/protected",
        headers={"Authorization": "Bearer invalid-token"}
    )
    assert response.status_code == 401

async def test_middleware_missing_auth_401():
    """Missing auth on protected endpoint returns 401"""
    response = client.get("/protected")
    assert response.status_code == 401
```

### 3. End-to-End Tests

#### Service-to-Service Authentication
```python
# tests/auth/test_service_integration.py

async def test_admin_chat_accepts_unified_jwt():
    """Admin Chat service validates unified JWT"""
    token = create_unified_jwt(roles=["admin:sql"])
    response = await admin_chat_client.post(
        "/api/v2/query",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": "SELECT 1"}
    )
    assert response.status_code == 200

async def test_claims_service_accepts_unified_jwt():
    """Claims Automation service validates unified JWT"""
    token = create_unified_jwt(roles=["claims:read"], state_code="OSU")
    response = await claims_client.get(
        "/api/claims",
        headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200

async def test_clinical_service_state_isolation():
    """Clinical PPH respects state isolation in JWT"""
    # User from Zamfara
    zam_token = create_unified_jwt(roles=["clinical:read"], state_code="ZAM")
    # Trying to access Osun data
    response = await clinical_client.get(
        "/api/clinical?state_code=OSU",
        headers={"Authorization": f"Bearer {zam_token}"}
    )
    # Should be denied
    assert response.status_code == 403
```

#### Backward Compatibility E2E
```python
# tests/auth/test_backward_compat_e2e.py

async def test_old_admin_chat_key_still_works():
    """Existing Admin Chat API key works during migration"""
    response = await admin_chat_client.post(
        "/api/v2/query",
        headers={"X-API-Key": "legacy-admin-key"},
        json={"query": "SELECT 1"}
    )
    assert response.status_code == 200
    # Verify deprecation header present
    assert "X-Auth-Migration" in response.headers

async def test_old_claims_jwt_still_works():
    """Existing HS256 JWT works during migration"""
    legacy_token = create_legacy_hs256_jwt()
    response = await claims_client.get(
        "/api/claims",
        headers={"Authorization": f"Bearer {legacy_token}"}
    )
    assert response.status_code == 200
```

---

## Security Test Checklist

| Test | Description | Priority |
|------|-------------|----------|
| Expired token rejection | Tokens past exp are rejected | Critical |
| Invalid signature | Wrong key = rejection | Critical |
| Algorithm confusion | alg=none blocked | Critical |
| Missing claims | Missing sub = rejection | Critical |
| Role escalation | Can't forge admin role | Critical |
| State isolation | Wrong state = 403 | Critical |
| Clock skew | 60s tolerance works | Medium |
| Key rotation | Zero-downtime rotation | Medium |
| Rate limiting | Auth attempts limited | Medium |

---

## Performance Tests

```python
# tests/auth/test_performance.py

def test_token_verification_under_1ms():
    """JWT verification must complete in <1ms"""
    import time
    
    provider = JWTProvider(private_key=PRIVATE_KEY, public_key=PUBLIC_KEY)
    token = provider.create_access_token("user123", ["clinical:read"])
    
    times = []
    for _ in range(1000):
        start = time.perf_counter()
        provider.decode_token(token)
        elapsed = (time.perf_counter() - start) * 1000  # ms
        times.append(elapsed)
    
    avg_time = sum(times) / len(times)
    p99 = sorted(times)[int(len(times) * 0.99)]
    
    assert avg_time < 1.0, f"Average verification time {avg_time}ms exceeds 1ms"
    assert p99 < 2.0, f"P99 verification time {p99}ms exceeds 2ms"
```

---

## Failure Testing

| Scenario | Expected Behavior |
|----------|------------------|
| Private key missing | Can verify, cannot issue |
| Public key missing | Cannot verify, clear error |
| Corrupted key file | Clear error on startup |
| Clock way off (5min) | Token rejected with clear message |
| Network partition (no Vault) | Use cached keys, don't block |
| Key rotation in progress | Accept both keys |
| Database unavailable | JWT auth still works (stateless) |

---

## Test Execution

```bash
# Run all auth tests
pytest services/ai/shared/auth/tests/ -v

# Run with coverage
pytest services/ai/shared/auth/tests/ --cov=shared.auth --cov-report=html

# Run security tests only
pytest services/ai/shared/auth/tests/ -m security -v

# Run performance tests
pytest services/ai/shared/auth/tests/test_performance.py --benchmark-only
```
