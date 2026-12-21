import type { HealthResponse } from "../api/health";

interface HealthStatusCardProps {
  health: HealthResponse | null;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
}

export function HealthStatusCard({
  health,
  loading,
  error,
  onRefresh,
}: HealthStatusCardProps) {
  return (
    <section className="card">
      <div className="card-header">
        <div>
          <h2>Platform Infrastructure Health</h2>
          <p className="muted">
            Live status of API, PostgreSQL, Redis, Storage, and Celery Worker
          </p>
        </div>
        <button className="btn" onClick={onRefresh} disabled={loading}>
          {loading ? "Checking..." : "Refresh"}
        </button>
      </div>

      {error && (
        <div className="alert alert-error">
          <strong>Backend unreachable:</strong> {error}
        </div>
      )}

      {health && (
        <>
          <div className="summary-row">
            <span>
              Overall Status:{" "}
              <strong className={`status-pill status-${health.status}`}>
                {health.status.toUpperCase()}
              </strong>
            </span>
            <span className="muted">Environment: {health.environment}</span>
          </div>

          <div className="dep-grid">
            {Object.entries(health.dependencies).map(([name, dep]) => (
              <div key={name} className="dep-item">
                <div className="dep-top">
                  <span className="dep-name">{name}</span>
                  <span
                    className={`status-dot ${
                      dep.healthy ? "dot-ok" : "dot-fail"
                    }`}
                  >
                    {dep.healthy ? "Healthy" : "Unavailable"}
                  </span>
                </div>
                <p className="dep-detail">{dep.detail}</p>
              </div>
            ))}
          </div>
        </>
      )}
    </section>
  );
}

