/**
 * PageSkeleton — skeleton shown during Suspense lazy-load.
 * Uses the design system's CSS variables so it respects light/dark mode.
 */
export default function PageSkeleton() {
  return (
    <div className="page-skeleton" aria-hidden="true">
      <div className="page-skeleton-bar" />

      <div className="page-skeleton-body">
        <div className="page-skeleton-header">
          <div className="sk-block sk-title" />
          <div className="sk-block sk-badge" />
        </div>

        <div className="page-skeleton-card">
          <div className="sk-block sk-upload-zone">
            <div className="sk-block sk-icon" />
            <div className="sk-block sk-line sk-line-md" />
            <div className="sk-block sk-line sk-line-sm" />
          </div>

          <div className="sk-divider" />

          <div className="sk-pills">
            <div className="sk-block sk-pill" />
            <div className="sk-block sk-pill" />
            <div className="sk-block sk-pill" />
          </div>

          <div className="sk-block sk-line sk-line-full" />
          <div className="sk-block sk-line sk-line-lg" />
        </div>

        <div className="page-skeleton-footer">
          <div className="sk-block sk-btn" />
          <div className="sk-block sk-btn sk-btn-primary" />
        </div>
      </div>
    </div>
  )
}
