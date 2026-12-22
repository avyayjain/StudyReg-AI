import { Card } from "../components/ui/Card";
import { Alert } from "../components/ui/Alert";

export function WorkspacePlaceholderPage({
  title,
  description,
}: {
  title: string;
  description: string;
}) {
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">{title}</h1>
        <p className="mt-1 text-sm text-slate-600">{description}</p>
      </div>
      <Card title="Phase 1G Foundation Route">
        <Alert tone="info">
          This protected route and layout shell are ready. Full interactive workflow implementation
          is scheduled for Phase 1H.
        </Alert>
      </Card>
    </div>
  );
}
