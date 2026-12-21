import { useEffect, useState } from "react";
import { fetchHealthOverview } from "./api/health";
import { Layout, type NavSection } from "./components/Layout";
import { CollectionActivityPage } from "./pages/CollectionActivityPage";
import { DocumentDetailPage } from "./pages/DocumentDetailPage";
import { DownloadsPage } from "./pages/DownloadsPage";
import { FindDocumentationPage } from "./pages/FindDocumentationPage";
import { MyDocumentsPage } from "./pages/MyDocumentsPage";
import { OverviewPage } from "./pages/OverviewPage";
import { SettingsPage } from "./pages/SettingsPage";

export function App() {
  const [activeSection, setActiveSection] = useState<NavSection>("overview");
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const [systemStatus, setSystemStatus] = useState<string | undefined>(undefined);

  useEffect(() => {
    void fetchHealthOverview()
      .then((h) => setSystemStatus(h.status))
      .catch(() => setSystemStatus("unavailable"));
  }, []);

  function handleNavigate(section: NavSection) {
    setSelectedDocId(null);
    setActiveSection(section);
  }

  function handleOpenDocument(documentId: string) {
    setSelectedDocId(documentId);
    setActiveSection("documents");
  }

  return (
    <Layout
      activeSection={activeSection}
      onNavigate={handleNavigate}
      systemStatus={systemStatus}
    >
      {activeSection === "overview" && <OverviewPage onNavigate={handleNavigate} />}
      {activeSection === "find" && <FindDocumentationPage />}
      {activeSection === "documents" &&
        (selectedDocId ? (
          <DocumentDetailPage
            documentId={selectedDocId}
            onBack={() => setSelectedDocId(null)}
          />
        ) : (
          <MyDocumentsPage onOpenDocument={handleOpenDocument} />
        ))}
      {activeSection === "downloads" && <DownloadsPage />}
      {activeSection === "activity" && <CollectionActivityPage />}
      {activeSection === "settings" && <SettingsPage />}
    </Layout>
  );
}

export default App;
