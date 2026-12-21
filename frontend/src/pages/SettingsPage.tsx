import { useCallback, useEffect, useState } from "react";
import { fetchHealthOverview, type HealthResponse } from "../api/health";
import { HealthStatusCard } from "../components/HealthStatusCard";
import { IngestionSection } from "../components/IngestionSection";
import { PdfSection } from "../components/PdfSection";
import { SapCatalogueSection } from "../components/SapCatalogueSection";

export function SettingsPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadHealth = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchHealthOverview();
      setHealth(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Backend unreachable");
      setHealth(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
  }, [loadHealth]);

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h2 className="page-title">Settings &amp; Advanced Tools</h2>
          <p className="page-subtitle">
            System health, registered SAP sources, robots policies, and single-document PDF tools
          </p>
        </div>
      </div>

      <HealthStatusCard
        health={health}
        loading={loading}
        error={error}
        onRefresh={() => void loadHealth()}
      />

      <SapCatalogueSection />

      <IngestionSection />

      <PdfSection />
    </div>
  );
}

