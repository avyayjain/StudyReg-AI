/** Centralized environment configuration for the StudyReg AI frontend. */

export interface AppEnvConfig {
  apiBaseUrl: string;
  appEnv: string;
}

export function normalizeBaseUrl(rawUrl: string | undefined): string {
  const trimmed = (rawUrl ?? "").trim();
  if (!trimmed) {
    return "";
  }
  return trimmed.replace(/\/+$/, "");
}

export function getAppEnv(): AppEnvConfig {
  return {
    apiBaseUrl: normalizeBaseUrl(import.meta.env.VITE_API_BASE_URL),
    appEnv: (import.meta.env.VITE_APP_ENV ?? "development").trim() || "development",
  };
}
