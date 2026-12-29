import { Languages } from 'lucide-react'
import { useT } from '@/i18n/LanguageContext'
import logo from '@/assets/logo.png'

/**
 * The app header. Not `<AppHeader>` itself: it mounts NotificationBell whenever
 * the user is signed in (a fetch, a 60s poll, a localStorage read) and opens its
 * overflow menu with the popover API, which would land in the top layer above
 * the modal. Same classes, so the same pixels.
 */
export function MockHeader({
  eyebrow,
  title,
  back,
  children,
}: {
  eyebrow: string
  title: string
  back: string
  children?: React.ReactNode
}) {
  return (
    <header className="app-header">
      <span className="app-header-back">← {back}</span>
      <div className="app-header-sep" aria-hidden="true" />
      <div className="brand">
        <div className="logo-box">
          <img src={logo} alt="" className="logo-img" />
        </div>
        <div className="brand-text">
          <div className="app-header-eyebrow">{eyebrow}</div>
          <h1 className="app-header-title">{title}</h1>
        </div>
      </div>
      <div className="app-header-actions">
        <div className="app-header-menu">{children}</div>
      </div>
    </header>
  )
}

/** LanguageToggle's markup, element for element. */
export function MockLang() {
  const { lang } = useT()
  return (
    <button type="button" className="lang-toggle">
      <Languages size={15} strokeWidth={2} />
      <span className="lang-toggle__code">{lang === 'en' ? 'EN' : 'ไทย'}</span>
      <span className="lang-toggle__name">{lang === 'en' ? 'English' : 'ไทย'}</span>
    </button>
  )
}
