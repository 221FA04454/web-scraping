import { useCallback, useEffect, useState } from "react";
import { fetchHealthOverview, type HealthResponse } from "../api/health";
import { ClassificationSection } from "../components/ClassificationSection";
import { HealthStatusCard } from "../components/HealthStatusCard";
import { IngestionSection } from "../components/IngestionSection";
import { PdfSection } from "../components/PdfSection";
import { SapCatalogueSection } from "../components/SapCatalogueSection";
import { TopicCollectionSection } from "../components/TopicCollectionSection";
import { TopicPublishingSection } from "../components/TopicPublishingSection";

export function DashboardPage() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const loadHealth = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchHealthOverview();
      setHealth(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unknown error");
      setHealth(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
  }, [loadHealth]);

  return (
    <div className="dashboard-stack">
      <HealthStatusCard
        health={health}
        loading={loading}
        error={error}
        onRefresh={() => void loadHealth()}
      />

      <SapCatalogueSection />

      <TopicCollectionSection />

      <ClassificationSection />

      <TopicPublishingSection />

      <IngestionSection />

      <PdfSection />
    </div>
  );
}

