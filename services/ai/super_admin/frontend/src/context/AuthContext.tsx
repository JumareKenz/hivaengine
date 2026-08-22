import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { api, setAccessToken, setOnAuthExpired } from '../api/client';
import type { AdminProfile, TokenResponseLike } from './authTypes';

interface AuthContextValue {
  admin: AdminProfile | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [admin, setAdmin] = useState<AdminProfile | null>(null);
  const [loading, setLoading] = useState(true);

  const clearSession = useCallback(() => {
    setAccessToken(null);
    setAdmin(null);
  }, []);

  useEffect(() => {
    setOnAuthExpired(clearSession);
    // Attempt a silent refresh on load — the httpOnly refresh cookie may still be valid
    // from a previous session even though the in-memory access token is gone.
    (async () => {
      try {
        const resp = await api.post<TokenResponseLike>('/auth/refresh');
        setAccessToken(resp.data.access_token);
        const me = await api.get<AdminProfile>('/auth/me');
        setAdmin(me.data);
      } catch {
        clearSession();
      } finally {
        setLoading(false);
      }
    })();
  }, [clearSession]);

  const login = useCallback(async (email: string, password: string) => {
    const resp = await api.post<TokenResponseLike>('/auth/login', { email, password });
    setAccessToken(resp.data.access_token);
    const me = await api.get<AdminProfile>('/auth/me');
    setAdmin(me.data);
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.post('/auth/logout');
    } finally {
      clearSession();
    }
  }, [clearSession]);

  return (
    <AuthContext.Provider value={{ admin, loading, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
