import { useEffect, useLayoutEffect, useRef, useState } from 'react';

import { useRouterState } from '@tanstack/react-router';

import { usePreferences } from '../../shared/preferences/context';
import { useCopy } from '../copy';
import { OVERVIEW_ROUTE } from './app-shell-navigation-config';
import { useToolbarStatusController } from './use-toolbar-status-controller';

const DESKTOP_NAVIGATION = '(min-width: 1280px)';

export function useAppShellController() {
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  });
  const { locale, setLocale, theme, setTheme } = usePreferences();
  const copy = useCopy();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [desktop, setDesktop] = useState(
    () => window.matchMedia(DESKTOP_NAVIGATION).matches,
  );
  const [desktopNavExpanded, setDesktopNavExpanded] = useState(true);
  const [commandOpen, setCommandOpen] = useState(false);
  const mobileNavRef = useRef<HTMLElement | null>(null);
  const mobileNavCloseRef = useRef<HTMLButtonElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const previousPathnameRef = useRef(pathname);
  const routeScrollPositionsRef = useRef(
    new Map<string, { left: number; top: number }>(),
  );
  const showFinancialStatus = true;
  const status = useToolbarStatusController(
    copy,
    locale,
    showFinancialStatus,
    desktop ? desktopNavExpanded : mobileNavOpen,
    pathname === OVERVIEW_ROUTE,
  );

  useLayoutEffect(() => {
    const content = contentRef.current;
    const previousPathname = previousPathnameRef.current;
    if (!content || previousPathname === pathname) {
      return;
    }

    routeScrollPositionsRef.current.set(previousPathname, {
      left: content.scrollLeft,
      top: content.scrollTop,
    });
    const nextPosition = routeScrollPositionsRef.current.get(pathname);
    content.scrollLeft = nextPosition?.left ?? 0;
    content.scrollTop = nextPosition?.top ?? 0;
    previousPathnameRef.current = pathname;
  }, [pathname]);

  useEffect(() => {
    if (!mobileNavOpen) {
      return;
    }

    const returnFocus = document.activeElement as HTMLElement | null;
    mobileNavCloseRef.current?.focus();

    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setMobileNavOpen(false);
      } else if (event.key === 'Tab') {
        const focusable = Array.from(
          mobileNavRef.current?.querySelectorAll<HTMLElement>(
            'a[href], button:not([disabled])',
          ) ?? [],
        ).filter((element) => element.getClientRects().length > 0);
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (!first || !last) return;
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener('keydown', handleEscape);
    return () => {
      window.removeEventListener('keydown', handleEscape);
      const activeElement = document.activeElement as HTMLElement | null;
      if (
        !activeElement ||
        activeElement === document.body ||
        mobileNavRef.current?.contains(activeElement)
      ) {
        returnFocus?.focus();
      }
    };
  }, [mobileNavOpen]);

  useEffect(() => {
    const media = window.matchMedia(DESKTOP_NAVIGATION);
    const syncNavigation = () => {
      setDesktop(media.matches);
      if (media.matches) setMobileNavOpen(false);
    };
    syncNavigation();
    media.addEventListener('change', syncNavigation);
    return () => media.removeEventListener('change', syncNavigation);
  }, []);

  useEffect(() => {
    const handleCommandKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const isInput =
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'SELECT' ||
          target.tagName === 'TEXTAREA' ||
          target.isContentEditable ||
          target.getAttribute('role') === 'textbox');

      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setMobileNavOpen(false);
        setCommandOpen(true);
        return;
      }
      if (
        event.key === '/' &&
        !isInput &&
        !event.metaKey &&
        !event.ctrlKey &&
        !event.altKey
      ) {
        event.preventDefault();
        setMobileNavOpen(false);
        setCommandOpen(true);
        return;
      }
      if (event.key === 'Escape') {
        setCommandOpen(false);
      }
    };

    window.addEventListener('keydown', handleCommandKey);
    return () => window.removeEventListener('keydown', handleCommandKey);
  }, []);

  return {
    closeCommand: () => setCommandOpen(false),
    closeMobileNav: () => setMobileNavOpen(false),
    commandOpen,
    contentRef,
    copy,
    desktopNavExpanded,
    locale,
    mobileNavCloseRef,
    mobileNavOpen,
    mobileNavRef,
    openCommand: () => setCommandOpen(true),
    pathname,
    setLocale,
    setTheme,
    showFinancialStatus,
    status,
    theme,
    toggleDesktopNav: () => setDesktopNavExpanded((expanded) => !expanded),
    toggleMobileNav: () => setMobileNavOpen((open) => !open),
  };
}
