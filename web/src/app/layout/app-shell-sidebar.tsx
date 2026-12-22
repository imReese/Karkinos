import type { RefObject } from 'react';

import { Link } from '@tanstack/react-router';
import { ChevronsLeft, X } from 'lucide-react';

import { KarkinosMark } from '../../shared/ui/brand/karkinos-mark';
import type { Locale } from '../../shared/preferences/context';
import type { AppCopy } from '../copy';
import {
  isNavigationItemActive,
  NAVIGATION_GROUPS,
} from './app-shell-navigation-config';
import type { sidebarSession } from './app-shell-status-model';

type AppShellSidebarProps = {
  copy: AppCopy;
  desktopNavExpanded: boolean;
  locale: Locale;
  mobileNavCloseRef: RefObject<HTMLButtonElement | null>;
  mobileNavOpen: boolean;
  mobileNavRef: RefObject<HTMLElement | null>;
  onDesktopToggle: () => void;
  onMobileNavClose: () => void;
  pathname: string;
  session: ReturnType<typeof sidebarSession>;
};

// Each scale is two hours. Keep the lunch break out of the elapsed intervals.
const SESSION_SCALES = ['09:30', '13:00'].map((start) => {
  const [hour, minute] = start.split(':').map(Number);
  return Array.from({ length: 9 }, (_, index) => {
    const minutes = hour * 60 + minute + index * 15;
    return [Math.floor(minutes / 60), minutes % 60]
      .map((part) => String(part).padStart(2, '0'))
      .join(':');
  });
});

function SessionHours({
  copy,
  session,
}: Pick<AppShellSidebarProps, 'copy' | 'session'>) {
  const labels = copy.shell.session;
  const phase = session?.phase ?? 'unknown';
  const observed = session && phase !== 'non_trading_day' ? session.time : null;
  return (
    <section
      className="app-sidebar-session"
      aria-label={copy.shell.marketSession}
    >
      <div className="app-session-heading">
        <strong className="font-semibold">{labels.market}</strong>
        <span aria-live="polite">{labels[phase].label}</span>
        {session?.phase === 'open' && (
          <time className="app-session-clock" title={copy.shell.lastSync}>
            {session.time}
          </time>
        )}
      </div>
      <div className="app-session-hours" title={labels.hours}>
        <span className="sr-only">{labels.hours}</span>
        {SESSION_SCALES.map((scale) => (
          <div key={scale[0]}>
            <ol className="app-session-intervals" aria-hidden="true">
              {scale.slice(1).map((end, i) => (
                <li
                  key={end}
                  title={scale[i] + ' – ' + end}
                  data-past={observed !== null && observed >= end}
                  data-current={
                    phase === 'open' &&
                    observed !== null &&
                    observed >= scale[i] &&
                    observed < end
                  }
                />
              ))}
            </ol>
            <div className="flex justify-between">
              <time>{scale[0]}</time>
              <span className="sr-only"> – </span>
              <time>{scale[scale.length - 1]}</time>
            </div>
          </div>
        ))}
      </div>
      <div className="app-sidebar-context">
        {session && <time dateTime={session.date}>{session.date}</time>}
        <span>{labels[phase].context}</span>
      </div>
    </section>
  );
}

export function AppShellSidebar({
  copy,
  desktopNavExpanded,
  locale,
  mobileNavCloseRef,
  mobileNavOpen,
  mobileNavRef,
  onDesktopToggle,
  onMobileNavClose,
  pathname,
  session,
}: AppShellSidebarProps) {
  const toggleLabel = desktopNavExpanded
    ? copy.shell.closeNavigation
    : copy.shell.openNavigation;
  return (
    <aside
      ref={mobileNavRef}
      id="app-shell-navigation"
      data-mobile-open={mobileNavOpen}
      data-desktop-expanded={desktopNavExpanded}
      role={mobileNavOpen ? 'dialog' : undefined}
      aria-modal={mobileNavOpen ? true : undefined}
      aria-label={
        mobileNavOpen ? `${copy.shell.navigation} · Karkinos` : undefined
      }
      className={`app-shell-sidebar fixed inset-y-0 left-0 z-[100] flex w-[min(84vw,280px)] shrink-0 flex-col border-r xl:relative xl:h-full xl:translate-x-0 ${mobileNavOpen ? 'translate-x-0' : '-translate-x-full'}`}
    >
      <div className="app-brand-lockup">
        <Link
          to="/"
          aria-label={copy.shell.publicHome}
          onClick={onMobileNavClose}
          className="flex min-w-0 items-center gap-2.5"
        >
          <span className="app-brand-glyph" aria-hidden="true">
            <KarkinosMark />
          </span>
          <span className="app-sidebar-brand-copy app-product-mark truncate whitespace-nowrap">
            Karkinos
          </span>
        </Link>
        <button
          ref={mobileNavCloseRef}
          type="button"
          className="app-nav-toggle inline-flex xl:hidden"
          aria-label={copy.shell.closeNavigation}
          onClick={onMobileNavClose}
        >
          <X aria-hidden="true" />
        </button>
        <button
          type="button"
          className="app-nav-toggle hidden xl:inline-flex"
          onClick={onDesktopToggle}
          aria-label={toggleLabel}
          aria-expanded={desktopNavExpanded}
          aria-controls="workspace-navigation"
          title={toggleLabel}
        >
          <ChevronsLeft className="app-nav-collapse-icon" aria-hidden="true" />
        </button>
      </div>

      <SessionHours copy={copy} session={session} />
      <nav
        id="workspace-navigation"
        className="app-nav-groups"
        aria-label={copy.shell.navigation}
      >
        {NAVIGATION_GROUPS.map((group) => (
          <div
            key={group.key}
            role="group"
            aria-label={group.label[locale]}
            className="app-nav-group"
          >
            <div aria-hidden="true" className="app-nav-group-label uppercase">
              {group.label[locale]}
            </div>
            {group.items.map((item) => {
              const active = isNavigationItemActive(pathname, item.to);
              const Icon = item.icon;
              const label = copy.shell.nav[item.key];
              return (
                <Link
                  key={item.to}
                  to={item.to}
                  aria-label={label}
                  aria-current={active ? 'page' : undefined}
                  onClick={onMobileNavClose}
                  data-testid={`sidebar-nav-${item.key}`}
                  className={`app-nav-item font-medium ${active ? 'app-nav-item-active' : ''}`}
                >
                  <Icon
                    data-testid={`sidebar-nav-${item.key}-icon`}
                    className="app-nav-icon"
                    aria-hidden="true"
                  />
                  <span className="app-nav-copy truncate">{label}</span>
                </Link>
              );
            })}
          </div>
        ))}
      </nav>
    </aside>
  );
}
