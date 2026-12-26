import type { Metadata } from 'next';
import './globals.css';

export const metadata: Metadata = {
  title: 'VoyageAI | Plan trips across India with real prices',
  description: 'AI agents search live train, flight and hotel prices plus real weather to plan your trip across India.',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header style={{
          background: 'var(--color-ink)',
          borderBottom: '1px solid rgba(255,255,255,0.08)',
          padding: '0.95rem var(--space-lg)',
        }}>
          <nav style={{ maxWidth: 1120, margin: '0 auto', display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <a href="/" style={{ display: 'inline-flex', alignItems: 'center', gap: 10, fontFamily: 'var(--font-display)', fontSize: '1.5rem', fontWeight: 600, color: '#fff', letterSpacing: '-0.01em' }}>
              <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true">
                <rect width="28" height="28" rx="8" fill="#0f8585" />
                <path d="M6 15.5 22 7l-5.2 14-3-5.6L6 15.5Z" fill="#fff" />
              </svg>
              <span>Voyage<span style={{ color: '#5fd1c4' }}>AI</span></span>
            </a>
            <span style={{ fontSize: '0.85rem', color: 'var(--color-on-dark-muted)', fontWeight: 500 }}>
              Real prices. Real weather. Real plans.
            </span>
          </nav>
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
