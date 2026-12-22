export function Spinner({ label = "Loading..." }: { label?: string }) {
  return (
    <div className="inline-flex items-center gap-2.5 text-sm text-slate-600" role="status" aria-live="polite">
      <span
        aria-hidden="true"
        className="h-4 w-4 animate-spin rounded-full border-2 border-blue-900 border-t-transparent"
      />
      <span>{label}</span>
    </div>
  );
}
