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
import type {
  AuthConfigResponse,
  LoginRequest,
  MeResponse,
  RegisterRequest,
  RegisterResponse,
} from "../types/api";

export interface AuthState {
  token: string | null;
  user: MeResponse | null;
  authConfig: AuthConfigResponse | null;
  isLoading: boolean;
  error: string | null;
  isAuthenticated: boolean;
  apiClient: StudyRegApiClient;
  login: (payload: LoginRequest) => Promise<void>;
  register: (payload: RegisterRequest) => Promise<RegisterResponse>;
  signOut: () => Promise<void>;
  refreshUser: () => Promise<void>;
  clearError: () => void;
}

const AuthContext = createContext<AuthState | null>(null);

export interface AuthProviderProps {
  children: ReactNode;
  clientFactory?: (options: {
    getToken: () => string | null;
    getCsrfToken: () => string | null;
    onUnauthorized: () => void;
  }) => StudyRegApiClient;
}

export function AuthProvider({ children, clientFactory }: AuthProviderProps) {
  const [user, setUser] = useState<MeResponse | null>(null);
  const [authConfig, setAuthConfig] = useState<AuthConfigResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const csrfTokenRef = useRef<string | null>(null);

  const clearSessionState = useCallback(() => {
    csrfTokenRef.current = null;
    setUser(null);
    setError(null);
    setIsLoading(false);
  }, []);

  const apiClient = useMemo(() => {
    const options = {
      getToken: () => null,
      getCsrfToken: () => csrfTokenRef.current,
      onUnauthorized: clearSessionState,
    };
    return clientFactory ? clientFactory(options) : new StudyRegApiClient(options);
  }, [clientFactory, clearSessionState]);

  const refreshUser = useCallback(async () => {
    setIsLoading(true);
    try {
      const session = await apiClient.getSession();
      csrfTokenRef.current = session.csrf_token;
      setUser(session.user);
      setError(null);
    } catch {
      csrfTokenRef.current = null;
      setUser(null);
    } finally {
      setIsLoading(false);
    }
  }, [apiClient]);

  useEffect(() => {
    let active = true;
    async function bootstrap() {
      try {
        const [config, session] = await Promise.allSettled([
          typeof apiClient.getAuthConfig === "function"
            ? apiClient.getAuthConfig()
            : Promise.reject(new Error("no config")),
          typeof apiClient.getSession === "function"
            ? apiClient.getSession()
            : Promise.reject(new Error("no session")),
        ]);
        if (!active) return;
        if (config.status === "fulfilled") {
          setAuthConfig(config.value);
        }
        if (session.status === "fulfilled") {
          csrfTokenRef.current = session.value.csrf_token;
          setUser(session.value.user);
        } else {
          csrfTokenRef.current = null;
          setUser(null);
        }
      } finally {
        if (active) setIsLoading(false);
      }
    }
    void bootstrap();
    return () => {
      active = false;
    };
  }, [apiClient]);

  const login = useCallback(
    async (payload: LoginRequest) => {
      setIsLoading(true);
      setError(null);
      try {
        const session = await apiClient.login(payload);
        csrfTokenRef.current = session.csrf_token;
        setUser(session.user);
      } catch (err) {
        csrfTokenRef.current = null;
        setUser(null);
        const message =
          err instanceof ApiError
            ? err.message
            : "Unable to sign in. Please check your credentials and try again.";
        setError(message);
        throw err;
      } finally {
        setIsLoading(false);
      }
    },
    [apiClient],
  );

  const register = useCallback(
    async (payload: RegisterRequest): Promise<RegisterResponse> => {
      setError(null);
      try {
        return await apiClient.register(payload);
      } catch (err) {
        const message =
          err instanceof ApiError
            ? err.message
            : "Unable to complete registration. Please try again.";
        setError(message);
        throw err;
      }
    },
    [apiClient],
  );

  const signOut = useCallback(async () => {
    try {
      await apiClient.logout();
    } catch {
      // Clear client state even if session is already expired server-side.
    } finally {
      clearSessionState();
    }
  }, [apiClient, clearSessionState]);

  const clearError = useCallback(() => setError(null), []);

  const value: AuthState = useMemo(
    () => ({
      token: null,
      user,
      authConfig,
      isLoading,
      error,
      isAuthenticated: Boolean(user),
      apiClient,
      login,
      register,
      signOut,
      refreshUser,
      clearError,
    }),
    [user, authConfig, isLoading, error, apiClient, login, register, signOut, refreshUser, clearError],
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
