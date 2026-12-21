import type { ReactNode } from "react";

export type NavSection =
  | "overview"
  | "find"
  | "documents"
  | "downloads"
  | "activity"
  | "settings";

interface LayoutProps {
  activeSection: NavSection;
  onNavigate: (section: NavSection) => void;
  systemStatus?: string;
  children: ReactNode;
}

const NAV_ITEMS: Array<{ id: NavSection; label: string; icon: string }> = [
  { id: "overview", label: "Overview", icon: "M3 12l2-2m0 0l7-7 7 7M5 10v10a1 1 0 001 1h3m10-11l2 2m-2-2v10a1 1 0 01-1 1h-3m-4 0h4" },
  { id: "find", label: "Find Documentation", icon: "M21 21l-4.35-4.35M11 19a8 8 0 100-16 8 8 0 000 16z" },
  { id: "documents", label: "My Documents", icon: "M7 21h10a2 2 0 002-2V9l-5-5H7a2 2 0 00-2 2v13a2 2 0 002 2z" },
  { id: "downloads", label: "Downloads", icon: "M4 16v2a2 2 0 002 2h12a2 2 0 002-2v-2M7 10l5 5 5-5M12 15V3" },
  { id: "activity", label: "Collection Activity", icon: "M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" },
  { id: "settings", label: "Settings", icon: "M12 15a3 3 0 100-6 3 3 0 000 6z" },
];

export function Layout({ activeSection, onNavigate, systemStatus, children }: LayoutProps) {
  return (
    <div className="hub-shell">
      <aside className="hub-sidebar">
        <div>
          <div className="hub-brand">
            <h1 className="hub-brand-title">SAP Documentation Hub</h1>
            <p className="hub-brand-sub">Universal SAP Documentation Collection Platform</p>
          </div>
          <nav className="hub-nav" aria-label="Main Navigation">
            {NAV_ITEMS.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`hub-nav-btn ${activeSection === item.id ? "active" : ""}`}
                onClick={() => onNavigate(item.id)}
              >
                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d={item.icon} />
                </svg>
                <span>{item.label}</span>
              </button>
            ))}
          </nav>
        </div>

        <div className="hub-sidebar-footer">
          <div>Platform Status: {systemStatus ? systemStatus.toUpperCase() : "Checking..."}</div>
          <div style={{ marginTop: "0.2rem" }}>v2.0.0</div>
        </div>
      </aside>

      <main className="hub-main">{children}</main>
    </div>
  );
}
