import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ApiError, StudyRegApiClient } from "../api/client";
import type { MeResponse } from "../types/api";

const TOKEN_STORAGE_KEY = "studyreg.auth.bearer_token";

export interface AuthState {
  token: string | null;
  user: MeResponse | null;
  isLoading: boolean;
  error: string | null;
  isAuthenticated: boolean;
  apiClient: StudyRegApiClient;
  signInWithToken: (token: string) => Promise<void>;
  signOut: () => void;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

function readStoredToken(): string | null {
  try {
    const raw = window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
    return raw && raw.trim() ? raw.trim() : null;
  } catch {
    return null;
  }
}

function writeStoredToken(token: string | null): void {
  try {
    if (token) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage unavailability in restricted browser contexts.
  }
}

export interface AuthProviderProps {
  children: ReactNode;
  clientFactory?: (options: {
    getToken: () => string | null;
    onUnauthorized: () => void;
  }) => StudyRegApiClient;
}

export function AuthProvider({ children, clientFactory }: AuthProviderProps) {
  const initialToken = readStoredToken();
  const [token, setToken] = useState<string | null>(initialToken);
  const [user, setUser] = useState<MeResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(Boolean(initialToken));
  const [error, setError] = useState<string | null>(null);

  const tokenRef = useRef<string | null>(token);
  tokenRef.current = token;

  const signOut = useCallback(() => {
    tokenRef.current = null;
    writeStoredToken(null);
    setToken(null);
    setUser(null);
    setError(null);
    setIsLoading(false);
  }, []);

  const apiClient = useMemo(() => {
    const options = {
      getToken: () => tokenRef.current,
      onUnauthorized: signOut,
    };
    return clientFactory ? clientFactory(options) : new StudyRegApiClient(options);
  }, [clientFactory, signOut]);

  const refreshUser = useCallback(async () => {
    if (!tokenRef.current) {
      setUser(null);
      setIsLoading(false);
      return;
    }
    setIsLoading(true);
    setError(null);
    try {
      const me = await apiClient.getMe();
      setUser(me);
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : "Unable to verify authentication session.";
      setError(message);
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        tokenRef.current = null;
        writeStoredToken(null);
        setToken(null);
        setUser(null);
      }
    } finally {
      setIsLoading(false);
    }
  }, [apiClient]);

  useEffect(() => {
    if (initialToken) {
      void refreshUser();
    }
  }, [initialToken, refreshUser]);

  const signInWithToken = useCallback(
    async (rawToken: string) => {
      const cleaned = rawToken.trim();
      if (!cleaned) {
        setError("Bearer token is required.");
        return;
      }
      tokenRef.current = cleaned;
      setIsLoading(true);
      setError(null);
      try {
        const me = await apiClient.getMe();
        writeStoredToken(cleaned);
        setToken(cleaned);
        setUser(me);
      } catch (err) {
        tokenRef.current = null;
        writeStoredToken(null);
        setToken(null);
        setUser(null);
        const message =
          err instanceof ApiError
            ? err.message
            : "Authentication failed while contacting StudyReg AI.";
        setError(message);
        throw err;
      } finally {
        setIsLoading(false);
      }
    },
    [apiClient],
  );

  const value: AuthState = useMemo(
    () => ({
      token,
      user,
      isLoading,
      error,
      isAuthenticated: Boolean(token && user),
      apiClient,
      signInWithToken,
      signOut,
      refreshUser,
    }),
    [token, user, isLoading, error, apiClient, signInWithToken, signOut, refreshUser],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside an AuthProvider.");
  }
  return ctx;
}
