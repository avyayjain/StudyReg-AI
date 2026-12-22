import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { Alert } from "../components/ui/Alert";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";

export function SignInPage() {
  const { isAuthenticated, isLoading, error, signInWithToken } = useAuth();
  const [tokenInput, setTokenInput] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  const navigate = useNavigate();
  const location = useLocation();

  const redirectTo =
    (location.state as { from?: { pathname?: string } } | null)?.from?.pathname || "/";

  if (isAuthenticated) {
    return <Navigate to={redirectTo} replace />;
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = tokenInput.trim();
    if (!trimmed) {
      setLocalError("Please enter a valid Bearer JWT issued by your institution or dev-auth.");
      return;
    }
    setLocalError(null);
    try {
      await signInWithToken(trimmed);
      navigate(redirectTo, { replace: true });
    } catch {
      // AuthContext populates `error` with the sanitized API error message.
    }
  }

  const displayError = localError ?? error;

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-12">
      <div className="w-full max-w-md space-y-6">
        <div className="text-center">
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">StudyReg AI</h1>
          <p className="mt-1 text-sm text-slate-600">
            University Study &amp; Examination Regulation Portal
          </p>
        </div>

        <Card
          title="Sign in with Institutional Token"
          subtitle="Authenticate using your OIDC or development Bearer JWT."
        >
          <form onSubmit={handleSubmit} className="space-y-4" noValidate>
            {displayError && (
              <Alert tone="error" title="Authentication error">
                {displayError}
              </Alert>
            )}

            <div>
              <label
                htmlFor="bearer-token"
                className="block text-sm font-medium text-slate-800"
              >
                Bearer JWT
              </label>
              <textarea
                id="bearer-token"
                name="bearerToken"
                rows={3}
                value={tokenInput}
                onChange={(e) => setTokenInput(e.target.value)}
                placeholder="Paste your signed JWT..."
                required
                className="mt-1.5 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-900 focus:outline-none"
              />
            </div>

            <Button type="submit" loading={isLoading} className="w-full">
              Verify Session &amp; Continue
            </Button>
          </form>
        </Card>
      </div>
    </div>
  );
}
