import { TopicPublishingSection } from "../components/TopicPublishingSection";

export function DownloadsPage() {
  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h2 className="page-title">Downloads</h2>
          <p className="page-subtitle">
            Create and download topic PDFs, module master PDFs, and ZIP archives from approved documents
          </p>
        </div>
      </div>

      <div className="alert alert-info">
        Only documents with explicitly approved topic mappings are included in generated PDFs and
        ZIP archives. Original uploaded and retrieved files can be downloaded individually from{" "}
        <strong>My Documents</strong>.
      </div>

      <TopicPublishingSection />
    </div>
  );
}

