import { useEffect, useState, type FormEvent } from "react";
import { Link, Navigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { Alert } from "../components/ui/Alert";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";
import type { PublicProgramOption } from "../types/api";

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

function passwordStrengthLabel(pw: string): { label: string; valid: boolean } {
  if (!pw) return { label: "At least 10 characters with a letter and a digit.", valid: false };
  const hasLen = pw.length >= 10;
  const hasAlpha = /[A-Za-z]/.test(pw);
  const hasDigit = /\d/.test(pw);
  const hasSymbol = /[^A-Za-z0-9]/.test(pw);
  if (hasLen && hasAlpha && hasDigit && (pw.length >= 14 || hasSymbol)) {
    return { label: "Strong password", valid: true };
  }
  if (hasLen && hasAlpha && hasDigit) {
    return { label: "Acceptable password", valid: true };
  }
  return { label: "Use at least 10 characters including a letter and a digit.", valid: false };
}

export function RegisterPage() {
  const { isAuthenticated, apiClient, error, register, clearError } = useAuth();
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [programId, setProgramId] = useState("");
  const [acceptTerms, setAcceptTerms] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [programs, setPrograms] = useState<PublicProgramOption[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    apiClient
      .listRegistrationPrograms()
      .then((items) => {
        if (active && Array.isArray(items)) setPrograms(items);
      })
      .catch(() => {
        // Optional programme picker degrades cleanly when empty.
      });
    return () => {
      active = false;
    };
  }, [apiClient]);

  if (isAuthenticated) {
    return <Navigate to="/" replace />;
  }

  const strength = passwordStrengthLabel(password);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    clearError();
    const cleanedName = fullName.trim();
    const cleanedEmail = email.trim();

    if (cleanedName.length < 2) {
      setLocalError("Please enter your full name.");
      return;
    }
    if (!EMAIL_RE.test(cleanedEmail)) {
      setLocalError("Please enter a valid email address.");
      return;
    }
    if (!strength.valid) {
      setLocalError(strength.label);
      return;
    }
    if (password !== confirmPassword) {
      setLocalError("Passwords do not match.");
      return;
    }
    if (!acceptTerms) {
      setLocalError("Please accept the terms and privacy notice to continue.");
      return;
    }

    setLocalError(null);
    setSubmitting(true);
    try {
      const result = await register({
        full_name: cleanedName,
        email: cleanedEmail,
        password,
        confirm_password: confirmPassword,
        program_id: programId || null,
        accept_terms: acceptTerms,
      });
      setSuccessMessage(result.message);
    } catch {
      // AuthContext populates sanitized `error`.
    } finally {
      setSubmitting(false);
    }
  }

  const displayError = localError ?? error;

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-12">
      <div className="w-full max-w-md space-y-6">
        <div className="text-center">
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">StudyReg AI</h1>
          <p className="mt-1 text-sm text-slate-600">
            Create a standard student account
          </p>
        </div>

        <Card
          title="Register"
          subtitle="New accounts receive student-level access only. Staff and admin roles require administrator approval."
        >
          {successMessage ? (
            <div className="space-y-4">
              <Alert tone="info" title="Account created">
                {successMessage}
              </Alert>
              <Link
                to="/sign-in"
                className="block w-full rounded-md bg-blue-900 px-4 py-2 text-center text-sm font-medium text-white hover:bg-blue-800"
              >
                Continue to Sign in
              </Link>
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="space-y-4" noValidate>
              {displayError && (
                <Alert tone="error" title="Registration error">
                  {displayError}
                </Alert>
              )}

              <div>
                <label htmlFor="reg-name" className="block text-sm font-medium text-slate-800">
                  Full name
                </label>
                <input
                  id="reg-name"
                  name="fullName"
                  type="text"
                  autoComplete="name"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  required
                  className="mt-1.5 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-900 focus:outline-none"
                />
              </div>

              <div>
                <label htmlFor="reg-email" className="block text-sm font-medium text-slate-800">
                  Institutional email
                </label>
                <input
                  id="reg-email"
                  name="email"
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="name@htw-berlin.de"
                  required
                  className="mt-1.5 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-900 focus:outline-none"
                />
              </div>

              {programs.length > 0 && (
                <div>
                  <label htmlFor="reg-program" className="block text-sm font-medium text-slate-800">
                    Study programme (optional)
                  </label>
                  <select
                    id="reg-program"
                    name="programId"
                    value={programId}
                    onChange={(e) => setProgramId(e.target.value)}
                    className="mt-1.5 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-900 focus:outline-none"
                  >
                    <option value="">Select later</option>
                    {programs.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.program_code} — {p.title}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div>
                <label htmlFor="reg-password" className="block text-sm font-medium text-slate-800">
                  Password
                </label>
                <div className="relative mt-1.5">
                  <input
                    id="reg-password"
                    name="password"
                    type={showPassword ? "text" : "password"}
                    autoComplete="new-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                    className="block w-full rounded-md border border-slate-300 bg-white px-3 py-2 pr-16 text-sm text-slate-900 focus:border-blue-900 focus:outline-none"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((prev) => !prev)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    className="absolute inset-y-0 right-0 px-3 text-xs font-medium text-slate-600 hover:text-slate-900"
                  >
                    {showPassword ? "Hide" : "Show"}
                  </button>
                </div>
                <p
                  className={`mt-1 text-xs ${strength.valid ? "text-emerald-700" : "text-slate-500"}`}
                >
                  {strength.label}
                </p>
              </div>

              <div>
                <label
                  htmlFor="reg-confirm-password"
                  className="block text-sm font-medium text-slate-800"
                >
                  Confirm password
                </label>
                <input
                  id="reg-confirm-password"
                  name="confirmPassword"
                  type={showPassword ? "text" : "password"}
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  required
                  className="mt-1.5 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-900 focus:outline-none"
                />
              </div>

              <label className="flex items-start gap-2 text-xs text-slate-700">
                <input
                  type="checkbox"
                  checked={acceptTerms}
                  onChange={(e) => setAcceptTerms(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-slate-300 text-blue-900 focus:ring-blue-900"
                />
                <span>
                  I acknowledge the StudyReg AI privacy notice and understand that automated
                  regulation summaries are not legally binding.
                </span>
              </label>

              <Button type="submit" loading={submitting} className="w-full">
                Create account
              </Button>

              <p className="text-center text-sm text-slate-600">
                Already have an account?{" "}
                <Link to="/sign-in" className="font-medium text-blue-900 hover:underline">
                  Sign in
                </Link>
              </p>
            </form>
          )}
        </Card>
      </div>
    </div>
  );
}
