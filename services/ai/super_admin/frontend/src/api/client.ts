import axios, { AxiosError, type InternalAxiosRequestConfig } from 'axios';

// Access token lives in memory only (never localStorage) — refresh relies on the
// httpOnly `hiva_sa_refresh` cookie the backend already sets on login (see super_admin's
// app/api/v1/auth.py), which JS can't read or leak. withCredentials lets that cookie flow.
let accessToken: string | null = null;
let onAuthExpired: (() => void) | null = null;

export function setAccessToken(token: string | null) {
  accessToken = token;
}

export function setOnAuthExpired(cb: () => void) {
  onAuthExpired = cb;
}

export const api = axios.create({
  baseURL: '/api/v1/admin',
  withCredentials: true,
});

api.interceptors.request.use((config) => {
  if (accessToken) {
    config.headers.Authorization = `Bearer ${accessToken}`;
  }
  return config;
});

let refreshInFlight: Promise<string | null> | null = null;

async function refreshAccessToken(): Promise<string | null> {
  try {
    const resp = await axios.post<{ access_token: string }>(
      '/api/v1/admin/auth/refresh',
      {},
      { withCredentials: true },
    );
    setAccessToken(resp.data.access_token);
    return resp.data.access_token;
  } catch {
    setAccessToken(null);
    return null;
  }
}

api.interceptors.response.use(
  (resp) => resp,
  async (error: AxiosError) => {
    const original = error.config as (InternalAxiosRequestConfig & { _retried?: boolean }) | undefined;
    if (error.response?.status === 401 && original && !original._retried) {
      original._retried = true;
      refreshInFlight ??= refreshAccessToken();
      const newToken = await refreshInFlight;
      refreshInFlight = null;
      if (newToken) {
        original.headers.Authorization = `Bearer ${newToken}`;
        return api(original);
      }
      onAuthExpired?.();
    }
    return Promise.reject(error);
  },
);
