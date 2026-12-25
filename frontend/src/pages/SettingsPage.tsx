import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Sun, Moon, Monitor, Check, Palette, SlidersHorizontal, ShieldCheck, Save } from "lucide-react";
import { cn, apiFetch } from "@/lib/utils";
import {
  getConfig,
  getConfigOptions,
  invalidateConfigCache,
} from "@/lib/app-data";
import type { ConfigOptionsResponse } from "@/lib/config-options";
import { LANGUAGE_OPTIONS, type Language } from "@/lib/i18n";
import { useI18n } from "@/lib/i18n-context";
import { Button } from "@/components/ui/button";
import "./settings.css";
import Settings from "@/pages/Settings";

function SettingGroup({ title, desc, icon: Icon, children }: {
  title: string;
  desc: string;
  icon: typeof Sun;
  children: React.ReactNode;
}) {
  return (
    <section className="settings-section">
      <div className="flex items-start gap-3">
        <span className="rounded-xl bg-[var(--accent-soft)] p-2.5 text-[var(--text-accent)]"><Icon size={19} /></span>
        <div>
          <h2 className="text-base font-semibold">{title}</h2>
          <p className="mt-1 text-[13px] leading-5 text-[var(--text-muted)]">{desc}</p>
        </div>
      </div>
      {children}
    </section>
  );
}

function ThemePreview({ mode }: { mode: string }) {
  return (
    <span className="theme-preview" aria-hidden="true">
      {(mode === "system" ? ["light", "dark"] : [mode]).map(scheme => (
        <span key={scheme} className={`sample-window sample-${scheme}`}>
          <span className="sample-nav"><i /><i /><i /></span>
          <span className="sample-content">
            <i />
            <span className="sample-chart">
              {[32, 54, 41, 78, 64, 95, 78, 100].map((height, index) =>
                <i key={index} style={{ height: `${height}%` }} />)}
            </span>
          </span>
        </span>
      ))}
    </span>
  );
}

const THEME_OPTIONS = [
  { value: "light", labelKey: "settings.theme.light", icon: Sun },
  { value: "dark", labelKey: "settings.theme.dark", icon: Moon },
  { value: "system", labelKey: "settings.theme.system", icon: Monitor },
] as const;

function ThemeSelector({
  theme,
  setTheme,
}: {
  theme: string;
  setTheme: (t: string) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="theme-picker" role="group" aria-label={t("settings.theme.title")}>
      {THEME_OPTIONS.map(({ value, labelKey, icon: Icon }) => (
        <button key={value} onClick={() => setTheme(value)} aria-pressed={theme === value}>
          <ThemePreview mode={value} />
          <span className="flex items-center justify-center gap-2 text-[13px]">
            <Icon size={15} />{t(labelKey)}
          </span>
          {theme === value && <span className="theme-check"><Check size={13} strokeWidth={3} /></span>}
        </button>
      ))}
    </div>
  );
}

function LanguageSelector({
  language,
  setLanguage,
}: {
  language: Language;
  setLanguage: (language: Language) => void;
}) {
  return (
    <div className="inline-flex rounded-xl border border-[var(--border)] bg-[var(--chip-bg)] p-1">
      {LANGUAGE_OPTIONS.map(({ value, label }) => (
        <button
          key={value}
          aria-pressed={language === value}
          onClick={() => setLanguage(value)}
          className={cn(
            "inline-flex items-center gap-2 rounded-lg px-4 py-1.5 text-[13px] font-medium transition-all",
            language === value
              ? "bg-[var(--bg-card)] text-[var(--text-accent)] shadow-sm"
              : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
          )}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

function GeneralTab({
  theme,
  setTheme,
}: {
  theme: string;
  setTheme: (t: string) => void;
}) {
  const { t, language, setLanguage } = useI18n();
  const [form, setForm] = useState<Record<string, string>>({});
  const [configOptions, setConfigOptions] =
    useState<ConfigOptionsResponse | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const mailCodeWait = form.registration_mail_code_timeout_seconds ?? "";
  const validMailCodeWait = mailCodeWait === "" ||
    (/^\d+$/.test(mailCodeWait) && Number(mailCodeWait) > 0 && Number(mailCodeWait) <= 2147483647);

  useEffect(() => {
    Promise.all([getConfig(), getConfigOptions()]).then(([cfg, opts]) => {
      setForm(cfg);
      setConfigOptions(opts);
    }).catch(() => setLoadError(true));
  }, []);

  const save = async () => {
    setSaving(true);
    setSaveError(false);
    try {
      await apiFetch("/config", {
        method: "PUT",
        body: JSON.stringify({ data: form }),
      });
      invalidateConfigCache();
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } catch {
      setSaveError(true);
    } finally {
      setSaving(false);
    }
  };

  const executorOptions = configOptions?.executor_options || [];
  const identityOptions = configOptions?.identity_mode_options || [];
  return (
    <div className="space-y-5">
      <div className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-3 bg-[var(--bg-base)] py-2">
        <h1 className="font-semibold">{t("settings.title.general")}</h1>
        <Button onClick={save} disabled={!configOptions || saving || !validMailCodeWait}>
          <Save className="mr-2 h-4 w-4" />
          {saved
            ? `${t("common.saved")} ✓`
            : saving
              ? t("common.saving")
              : t("common.saveSettings")}
        </Button>
      </div>
      {saveError && <p role="alert" className="text-sm text-red-500">{t("settings.saveError")}</p>}
      <SettingGroup icon={Palette} title={t("settings.theme.title")} desc={t("settings.theme.desc")}>
        <ThemeSelector theme={theme} setTheme={setTheme} />
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-soft)] pt-4">
          <div>
            <h3 className="text-sm font-medium">{t("language.title")}</h3>
            <p className="mt-1 text-xs text-[var(--text-muted)]">{t("language.desc")}</p>
          </div>
          <LanguageSelector language={language} setLanguage={setLanguage} />
        </div>
      </SettingGroup>

      {loadError && <p role="alert" className="text-sm text-red-500">{t("settings.loadError")}</p>}
      {!loadError && !configOptions && <p role="status">{t("common.loading")}</p>}
      {configOptions && <>
        <SettingGroup icon={SlidersHorizontal}
          title={t("settings.defaultStrategy.title")}
          desc={t("settings.defaultStrategy.desc")}
        >
          <div className="divide-y divide-[var(--border-soft)] border-t border-[var(--border-soft)]">
            <SettingRow label={t("settings.defaultIdentity")}>
              <select aria-label={t("settings.defaultIdentity")}
                value={
                  form.default_identity_provider ||
                  identityOptions[0]?.value ||
                  ""
                }
                onChange={(e) =>
                  setForm((f) => ({
                    ...f,
                    default_identity_provider: e.target.value,
                  }))
                }
                className="control-surface"
              >
                {identityOptions.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            </SettingRow>
            <SettingRow label={t("settings.defaultExecutor")}>
              <select aria-label={t("settings.defaultExecutor")}
                value={form.default_executor || executorOptions[0]?.value || ""}
                onChange={(e) =>
                  setForm((f) => ({ ...f, default_executor: e.target.value }))
                }
                className="control-surface"
              >
                {executorOptions.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </select>
            </SettingRow>
            <SettingRow label={t("settings.reviewMailboxTimeout")}>
              <label className="flex items-center gap-2 text-sm text-[var(--text-secondary)]">
                <input type="checkbox" className="setting-switch"
                  aria-label={t("settings.reviewMailboxTimeout")}
                  checked={form.review_mailbox_on_code_timeout === "true"}
                  onChange={(e) => setForm((f) => ({ ...f, review_mailbox_on_code_timeout: String(e.target.checked) }))} />
                {t("settings.reviewMailboxTimeoutHint")}
              </label>
            </SettingRow>
            <SettingRow label={t("settings.mailCodeWait")}>
              <input className="control-surface w-full" inputMode="numeric"
                aria-label={t("settings.mailCodeWait")} aria-invalid={!validMailCodeWait}
                aria-describedby={validMailCodeWait ? undefined : "mail-code-wait-error"}
                placeholder={t("settings.mailCodeWaitDefault")} value={mailCodeWait}
                onChange={(event) => {
                  const value = event.target.value;
                  setForm((previous) => ({ ...previous, registration_mail_code_timeout_seconds: value }));
                }} />
              {!validMailCodeWait && (
                <p id="mail-code-wait-error" role="alert" className="mt-1 text-xs text-red-500">
                  {t("settings.mailCodeWaitInvalid")}
                </p>
              )}
            </SettingRow>
          </div>
        </SettingGroup>

        <SettingGroup icon={ShieldCheck}
          title={t("settings.accountValidity.title")}
          desc={t("settings.accountValidity.desc")}
        >
          <div className="divide-y divide-[var(--border-soft)] border-t border-[var(--border-soft)]">
            <SettingRow label={t("settings.accountValidity.enabled")}>
              <label className="flex items-center justify-end gap-2 text-sm text-[var(--text-secondary)]">
                <input type="checkbox" aria-label={t("settings.accountValidity.enabled")} checked={form.account_validity_auto_enabled === "true"}
                  onChange={(e) => setForm((f) => ({ ...f, account_validity_auto_enabled: String(e.target.checked) }))}
                  className="setting-switch" />
                {form.account_validity_auto_enabled === "true" ? t("common.enabled") : t("common.disabled")}
              </label>
            </SettingRow>
            {form.account_validity_auto_enabled === "true" && <>
              {[
                ["account_validity_startup_delay_seconds", t("settings.accountValidity.startupDelay"), 0, 86400],
                ["account_validity_interval_minutes", t("settings.accountValidity.interval"), 5, 43200],
                ["account_validity_batch_limit", t("settings.accountValidity.batchLimit"), 1, 1000],
                ["account_validity_concurrency", t("settings.accountValidity.concurrency"), 1, 20],
                ["account_validity_request_timeout_seconds", t("settings.accountValidity.timeout"), 5, 300],
              ].map(([key, label, min, max]) => (
                <SettingRow key={String(key)} label={String(label)}>
                  <input type="number" aria-label={String(label)} min={Number(min)} max={Number(max)} value={form[String(key)] || ""}
                    onChange={(e) => setForm((f) => ({ ...f, [String(key)]: e.target.value }))}
                    className="control-surface w-full" />
                </SettingRow>
              ))}
              <SettingRow label={t("settings.accountValidity.proxyMode")}>
                <select aria-label={t("settings.accountValidity.proxyMode")} value={form.account_validity_proxy_mode || "direct"}
                  onChange={(e) => setForm((f) => ({ ...f, account_validity_proxy_mode: e.target.value }))}
                  className="control-surface w-full">
                  <option value="direct">{t("settings.accountValidity.proxyDirect")}</option>
                  <option value="manual">{t("settings.accountValidity.proxyManual")}</option>
                  <option value="proxy_service">{t("settings.accountValidity.proxyService")}</option>
                </select>
              </SettingRow>
              {form.account_validity_proxy_mode === "manual" && (
                <SettingRow label={t("settings.accountValidity.proxyUrl")}>
                  <input aria-label={t("settings.accountValidity.proxyUrl")} value={form.account_validity_proxy_url || ""}
                    onChange={(e) => setForm((f) => ({ ...f, account_validity_proxy_url: e.target.value }))}
                    placeholder="http://127.0.0.1:7890" className="control-surface w-full" />
                </SettingRow>
              )}
              <p className="pt-3 text-xs leading-5 text-[var(--text-muted)]">{t("settings.accountValidity.invalidRule")}</p>
            </>}
          </div>
        </SettingGroup>

      </>}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/*  Setting row — label + control                                      */
/* ------------------------------------------------------------------ */
function SettingRow({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="setting-row" role="group" aria-label={label}>
      <span className="text-sm font-medium text-[var(--text-secondary)]">{label}</span>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

function MailboxConfigTab() {
  const { t } = useI18n();
  const [form, setForm] = useState<Record<string, string>>({});
  const [configOptions, setConfigOptions] = useState<ConfigOptionsResponse | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  const retryLimit = form.mailbox_retry_limit ?? "";
  const cooldown = form.mailbox_failure_cooldown_seconds ?? "";
  const validRetryLimit = /^\d+$/.test(retryLimit) && Number(retryLimit) >= 1 && Number(retryLimit) <= 100;
  const validCooldown = /^\d+$/.test(cooldown) && Number(cooldown) >= 0 && Number(cooldown) <= 86400;

  useEffect(() => {
    Promise.all([getConfig(), getConfigOptions()]).then(([cfg, opts]) => {
      setForm(cfg);
      setConfigOptions(opts);
    }).catch(() => setLoadError(true));
  }, []);

  const save = async () => {
    setSaving(true);
    setSaveError(false);
    try {
      await apiFetch("/config", {
        method: "PUT",
        body: JSON.stringify({ data: form }),
      });
      invalidateConfigCache();
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } catch {
      setSaveError(true);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-3 bg-[var(--bg-base)] py-2">
        <h1 className="font-semibold">{t("settings.title.mailboxConfig")}</h1>
        <Button
          onClick={save}
          disabled={!configOptions || saving || !validRetryLimit || !validCooldown}
        >
          <Save className="mr-2 h-4 w-4" />
          {saved
            ? `${t("common.saved")} ✓`
            : saving
              ? t("common.saving")
              : t("common.saveSettings")}
        </Button>
      </div>
      {saveError && <p role="alert" className="text-sm text-red-500">{t("settings.saveError")}</p>}
      {loadError && <p role="alert" className="text-sm text-red-500">{t("settings.loadError")}</p>}
      {!loadError && !configOptions && <p role="status">{t("common.loading")}</p>}
      {configOptions && <>
        <SettingGroup
          icon={ShieldCheck}
          title={t("settings.mailboxRetry.title")}
          desc={t("settings.mailboxRetry.desc")}
        >
          <div className="divide-y divide-[var(--border-soft)] border-t border-[var(--border-soft)]">
            <SettingRow label={t("settings.mailboxRetry.retryLimit")}>
              <input
                className="control-surface w-full"
                inputMode="numeric"
                aria-label={t("settings.mailboxRetry.retryLimit")}
                aria-invalid={!validRetryLimit}
                aria-describedby={validRetryLimit ? undefined : "mailbox-retry-limit-error"}
                placeholder="3"
                value={retryLimit}
                onChange={(event) => {
                  const value = event.target.value;
                  setForm((previous) => ({ ...previous, mailbox_retry_limit: value }));
                }}
              />
              {!validRetryLimit && (
                <p id="mailbox-retry-limit-error" role="alert" className="mt-1 text-xs text-red-500">
                  {t("settings.mailboxRetry.retryLimitInvalid")}
                </p>
              )}
            </SettingRow>
            <SettingRow label={t("settings.mailboxRetry.cooldown")}>
              <input
                className="control-surface w-full"
                inputMode="numeric"
                aria-label={t("settings.mailboxRetry.cooldown")}
                aria-invalid={!validCooldown}
                aria-describedby={validCooldown ? undefined : "mailbox-cooldown-error"}
                placeholder="10"
                value={cooldown}
                onChange={(event) => {
                  const value = event.target.value;
                  setForm((previous) => ({ ...previous, mailbox_failure_cooldown_seconds: value }));
                }}
              />
              {!validCooldown && (
                <p id="mailbox-cooldown-error" role="alert" className="mt-1 text-xs text-red-500">
                  {t("settings.mailboxRetry.cooldownInvalid")}
                </p>
              )}
            </SettingRow>
          </div>
          <p className="pt-3 text-xs leading-5 text-[var(--text-muted)]">
            {t("settings.mailboxRetry.hint")}
          </p>
        </SettingGroup>
      </>}
    </div>
  );
}

export default function SettingsPage({
  theme,
  setTheme,
}: {
  theme: string;
  setTheme: (t: string) => void;
}) {
  const { t } = useI18n();
  const [searchParams] = useSearchParams();
  const requestedTab = searchParams.get("tab") || "general";
  const tab = ["general", "mailbox", "mailbox-config", "sms", "proxy", "push"].includes(requestedTab)
    ? requestedTab
    : "general";

  const configTabs = ["mailbox", "sms", "proxy", "push"];
  const isConfigTab = configTabs.includes(tab);

  // Page title mapping
  const titles: Record<string, string> = {
    mailbox: t("settings.title.mailbox"),
    sms: t("settings.title.sms"),
    proxy: t("settings.title.proxy"),
    push: t("settings.title.push"),
  };

  return (
    <div className="mx-auto max-w-4xl">
      {isConfigTab && <h1 className="mb-5 font-semibold">{titles[tab]}</h1>}

      {tab === "general" && <GeneralTab theme={theme} setTheme={setTheme} />}
      {tab === "mailbox-config" && <MailboxConfigTab />}
      {isConfigTab && <Settings key={tab} providerType={tab as "mailbox" | "sms" | "proxy" | "push"} />}
    </div>
  );
}
