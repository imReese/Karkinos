import { ChevronDown } from 'lucide-react';
import type {
  Locale,
  ThemePreference,
} from '../../../shared/preferences/context';
import type { SettingsPageController } from './settings-page-controller';
import {
  BeaconDot,
  getErrorMessage,
  InlineNotice,
  PreferenceGroup,
  RegisterRow,
  SettingsDisclosure,
} from './settings-view-primitives';

export function SettingsPreferencesWorkspace({
  controller,
}: {
  controller: SettingsPageController;
}) {
  const {
    copy,
    locale,
    notificationConfigured,
    notificationType,
    safetyRows,
    setLocale,
    setTheme,
    testNotification,
    theme,
  } = controller;
  const localOnly = notificationType === 'console';
  const localNotice =
    locale === 'zh'
      ? '仅日志，未启用手机推送'
      : 'Local service log only. No phone notifications.';

  return (
    <aside className="min-w-0 space-y-4">
      <div className="grid gap-4 lg:grid-cols-2">
        <SettingsDisclosure
          testId="settings-preferences-disclosure"
          title={copy.settings.preferences}
          detail={copy.settings.preferencesDetail}
          badge={
            <span className="app-type-micro rounded-full border border-[var(--app-border)] px-2 py-0.5 text-[var(--app-muted)]">
              {locale === 'zh' ? '右上角可快捷切换' : 'Quick toggle in top nav'}
            </span>
          }
        >
          <div className="divide-y divide-[var(--app-divider)]">
            <PreferenceGroup
              label={copy.shell.theme}
              helper={copy.settings.localOnly}
              options={[
                ['dark', copy.settings.themeMocha],
                ['light', copy.settings.themeLatte],
                ['system', copy.settings.themeSystem],
              ]}
              value={theme}
              onChange={(value) => setTheme(value as ThemePreference)}
            />
            <PreferenceGroup
              label={copy.shell.language}
              helper={copy.settings.localOnly}
              options={[
                ['zh', copy.settings.languageZh],
                ['en', copy.settings.languageEn],
              ]}
              value={locale}
              onChange={(value) => setLocale(value as Locale)}
            />
          </div>
        </SettingsDisclosure>

        <SettingsDisclosure
          testId="settings-notifications-disclosure"
          title={copy.settings.notifications}
          detail={copy.settings.notificationsDetail}
        >
          <div className="space-y-2.5">
            <div className="divide-y divide-[var(--app-divider)]">
              <RegisterRow
                label={copy.settings.notificationType}
                value={notificationType}
                tone={
                  localOnly ||
                  notificationType === copy.settings.notificationUnavailable
                    ? 'neutral'
                    : 'success'
                }
              />
              <RegisterRow
                label={copy.settings.notificationStatus}
                value={
                  localOnly
                    ? localNotice
                    : notificationConfigured
                      ? copy.settings.notificationConfigured
                      : copy.settings.notificationMissingCredential
                }
                tone={
                  notificationConfigured && !localOnly ? 'success' : 'neutral'
                }
              />
            </div>
            <div className="flex flex-wrap items-center gap-3 pt-1">
              <button
                type="button"
                className="app-button-secondary inline-flex items-center gap-1.5 rounded-[var(--app-radius-control)] px-3 py-1.5 text-xs font-semibold disabled:cursor-not-allowed disabled:opacity-60"
                disabled={testNotification.isPending || !notificationConfigured}
                aria-busy={testNotification.isPending}
                onClick={() => testNotification.mutate()}
              >
                {notificationConfigured && !localOnly ? (
                  <BeaconDot
                    tone="success"
                    pulse={testNotification.isPending}
                  />
                ) : null}
                {testNotification.isPending
                  ? copy.settings.testingNotification
                  : localOnly
                    ? locale === 'zh'
                      ? '测试日志输出'
                      : 'Test log output'
                    : copy.settings.testNotification}
              </button>
              {testNotification.isSuccess || testNotification.isError ? (
                <div className="text-xs" aria-live="polite">
                  {testNotification.isSuccess ? (
                    testNotification.data.status === 'console_only' ? (
                      <span>
                        {locale === 'zh'
                          ? '已写入本机日志，未发送手机推送。'
                          : 'Logged locally. No push was sent.'}
                      </span>
                    ) : testNotification.data.status === 'ok' ? (
                      <span className="font-medium text-[var(--app-success-text)]">
                        ✓ {copy.settings.notificationOk}
                      </span>
                    ) : (
                      <span className="font-medium text-[var(--app-danger-text)]">
                        ✕{' '}
                        {`${copy.settings.notificationFailed}: ${testNotification.data.message}`}
                      </span>
                    )
                  ) : testNotification.isError ? (
                    <span className="font-medium text-[var(--app-danger-text)]">
                      ✕{' '}
                      {`${copy.settings.notificationFailed}: ${getErrorMessage(
                        testNotification.error,
                        copy.settings.notificationFailed,
                      )}`}
                    </span>
                  ) : null}
                </div>
              ) : null}
            </div>
            <details className="group rounded-[var(--app-radius-control)] border border-[color-mix(in_srgb,var(--app-border)_28%,transparent)] bg-[color-mix(in_srgb,var(--app-surface-0)_8%,transparent)] p-2.5 text-xs">
              <summary className="flex cursor-pointer select-none items-center justify-between font-medium text-[var(--app-text)] outline-hidden [&::-webkit-details-marker]:hidden">
                <span>
                  {locale === 'zh'
                    ? '如何配置手机提醒？'
                    : 'How do I set up notifications?'}
                </span>
                <ChevronDown
                  aria-hidden="true"
                  className="size-3.5 shrink-0 transition-transform duration-[var(--app-motion-fast)] ease-[var(--app-ease-standard)] motion-reduce:transition-none group-open:rotate-180 text-[var(--app-text-tertiary)]"
                />
              </summary>
              <p className="app-muted mt-2 border-t border-[var(--app-divider)] pt-2 leading-relaxed [overflow-wrap:anywhere]">
                {locale === 'zh'
                  ? '将服务配置中的 server.notification.type 设为 telegram 或 wechat。Telegram 需要环境变量 KARKINOS_TELEGRAM_BOT_TOKEN 和 KARKINOS_TELEGRAM_CHAT_ID，微信需要 KARKINOS_WECHAT_SENDKEY。重启服务后发送测试通知，并在手机上确认收到。'
                  : 'Set server.notification.type to telegram or wechat. Set KARKINOS_TELEGRAM_BOT_TOKEN and KARKINOS_TELEGRAM_CHAT_ID for Telegram, or KARKINOS_WECHAT_SENDKEY for WeChat, in the service environment. Restart, send a test and confirm receipt on your phone.'}
              </p>
              <p className="app-muted mt-2 leading-relaxed [overflow-wrap:anywhere]">
                {locale === 'zh'
                  ? '微信通过第三方 Server 酱 Turbo 转发。Telegram 请先在私聊中启动机器人。只配置本人接收的渠道。盘中回到限价的提醒默认留在本机，如需外发，在 server.notification 中设置 intraday_ticket_alerts 为 true，每个交易日最多一次。关闭该项可停止盘中推送，切回 console 可停止全部外发。'
                  : 'WeChat uses ServerChan Turbo. Start your Telegram bot in a private chat first. Use only your own destination. Set server.notification.intraday_ticket_alerts to true to opt in to at most one limit-return notification per trading day. Disable it to stop these alerts, or switch to console to stop all external messages.'}
              </p>
            </details>
          </div>
        </SettingsDisclosure>
      </div>

      <SettingsDisclosure
        testId="settings-data-safety-disclosure"
        title={copy.settings.dataSafety}
        detail={copy.settings.dataSafetyDetail}
      >
        <div
          className="grid gap-2 border-y border-[var(--app-divider)] py-2.5"
          data-settings-surface="flat"
        >
          <div className="flex items-center justify-between gap-3 pb-1">
            <div className="text-xs font-semibold text-[var(--app-text)]">
              {copy.settings.safetyRegister}
            </div>
            <span className="app-type-micro rounded-full border border-[color-mix(in_srgb,var(--app-border)_24%,transparent)] px-2 py-0.5 font-medium text-[var(--app-soft)]">
              {copy.settings.noAutoTrading}
            </span>
          </div>
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            {safetyRows.map((row) => (
              <div
                key={row.label}
                className="flex flex-col justify-between gap-1.5 rounded-[var(--app-radius-control)] border border-[var(--app-divider)] bg-[color-mix(in_srgb,var(--app-surface-0)_8%,transparent)] p-2.5"
              >
                <RegisterRow
                  label={row.label}
                  value={row.value}
                  tone={row.tone}
                  ariaLabelPrefix="Safety item"
                />
                <div className="app-muted app-type-micro leading-snug">
                  {row.detail}
                </div>
              </div>
            ))}
          </div>
        </div>
        <InlineNotice
          tone="neutral"
          title={copy.settings.deferred}
          detail={copy.settings.deferredDetail}
        />
      </SettingsDisclosure>
    </aside>
  );
}
