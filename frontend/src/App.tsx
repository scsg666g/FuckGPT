import {
  BrowserRouter,
  NavLink,
  Link,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { getAuthToken, setAuthToken, API, cn } from "@/lib/utils";
import { I18nProvider, useI18n } from "@/lib/i18n-context";
import type { TranslationKey } from "@/lib/i18n";
import Dashboard from "@/pages/Dashboard";
import brandIcon from "./brand.svg";
import UpdateBanner from "@/components/UpdateBanner";
import WelcomeDialog from "@/components/WelcomeDialog";
import {
  LayoutDashboard,
  Moon,
  Settings as SettingsIcon,
  Sun,
  Monitor,
  Languages,
  Users,
  Mail,
  ListChecks,
  GitBranch,
  PanelLeftClose,
  PanelLeft,
  ScanLine,
  ChevronRight,
  Menu,
  X,
  MessagesSquare,
  Bot,
  SlidersHorizontal,
  RotateCcw,
} from "lucide-react";

const Accounts = lazy(() => import("@/pages/Accounts"));
const MailboxResources = lazy(() => import("@/pages/MailboxResources"));
const TaskHistory = lazy(() => import("@/pages/TaskHistory"));
const Workflows = lazy(() => import("@/pages/Workflows"));
const SettingsPage = lazy(() => import("@/pages/SettingsPage"));
const KakaoPipeline = lazy(() => import("@/pages/KakaoPipeline"));
const AutoRegisterPage = lazy(() => import("@/pages/AutoRegisterPage"));

type NavItem = {
  path: string;
  labelKey?: TranslationKey;
  label?: string;
  icon: typeof Users;
  exact?: boolean;
};

const SETTINGS_NAV_ITEMS: { labelKey: TranslationKey; hash: string }[] = [
  { labelKey: "nav.settings.general", hash: "general" },
  { labelKey: "nav.settings.mailbox", hash: "mailbox" },
  { labelKey: "nav.settings.mailboxConfig", hash: "mailbox-config" },
  { labelKey: "nav.settings.sms", hash: "sms" },
  { labelKey: "nav.settings.proxy", hash: "proxy" },
  { labelKey: "nav.settings.push", hash: "push" },
];

const AUTO_REGISTER_NAV_ITEMS = [
  { tab: "config", label: "注册配置" },
  { tab: "recovery", label: "待复核恢复" },
] as const;

const NAV_ITEMS: NavItem[] = [
  { path: "/", labelKey: "nav.dashboard", icon: LayoutDashboard, exact: true },
  { path: "/accounts/chatgpt", labelKey: "nav.chatgptAccounts", icon: Users },
  { path: "/kakao-pipeline", label: "Kakao 流水线", icon: ScanLine },
  { path: "/mailboxes", labelKey: "nav.mailboxResources", icon: Mail },
  { path: "/tasks", labelKey: "nav.tasks", icon: ListChecks },
  { path: "/auto-register", label: "自动注册", icon: Bot },
  { path: "/workflows", labelKey: "nav.workflows", icon: GitBranch },
  { path: "/settings", labelKey: "nav.settings", icon: SettingsIcon },
];

const NAV_GROUPS = [
  { title: "nav.workspace", paths: ["/", "/accounts/chatgpt", "/mailboxes"] },
  { title: "nav.activity", paths: ["/tasks", "/auto-register", "/workflows", "/kakao-pipeline"] },
  { title: "nav.system", paths: ["/settings"] },
] as const;

function Brand() {
  return (
    <div className="brand">
      <img src={brandIcon} alt="" width="32" height="32" />
      <span>FuckGPT</span>
    </div>
  );
}

function SettingsLinks() {
  const { t } = useI18n();
  const { search } = useLocation();
  const tab = new URLSearchParams(search).get("tab");
  const currentTab = SETTINGS_NAV_ITEMS.find(item => item.hash === tab)?.hash || "general";
  return (
    <nav className="settings-links" aria-label={t("nav.settings")}>
      {SETTINGS_NAV_ITEMS.map(item => (
        <Link key={item.hash} to={`/settings?tab=${item.hash}`}
          aria-current={currentTab === item.hash ? "page" : undefined}>
          {t(item.labelKey)}
        </Link>
      ))}
    </nav>
  );
}

function AutoRegisterLinks() {
  const { search } = useLocation();
  const currentTab = new URLSearchParams(search).get("tab") === "recovery" ? "recovery" : "config";
  return (
    <nav className="settings-links" aria-label="自动注册子菜单">
      {AUTO_REGISTER_NAV_ITEMS.map(item => (
        <Link key={item.tab} to={`/auto-register?tab=${item.tab}`}
          aria-current={currentTab === item.tab ? "page" : undefined}>
          {item.label}
        </Link>
      ))}
    </nav>
  );
}

function AutoRegisterContextSidebar() {
  const { search } = useLocation();
  const currentTab = new URLSearchParams(search).get("tab") === "recovery" ? "recovery" : "config";
  return (
    <aside className="auto-register-context-sidebar" aria-label="自动注册工作区">
      <div className="auto-context-heading">
        <span className="auto-context-orb"><Bot size={18} /></span>
        <div>
          <strong>自动注册中枢</strong>
          <span>REGISTRATION CORE</span>
        </div>
      </div>
      <div className="auto-context-rule" />
      <div className="auto-context-label">工作区导航</div>
      <nav className="auto-context-nav">
        {AUTO_REGISTER_NAV_ITEMS.map(item => {
          const active = currentTab === item.tab;
          const Icon = item.tab === "config" ? SlidersHorizontal : RotateCcw;
          return (
            <Link key={item.tab} to={`/auto-register?tab=${item.tab}`} className={cn("auto-context-link", active && "is-active")} aria-current={active ? "page" : undefined}>
              <span className="auto-context-link-icon"><Icon size={16} /></span>
              <span>{item.label}</span>
              <ChevronRight className="auto-context-chevron" size={14} />
            </Link>
          );
        })}
      </nav>
      <div className="auto-context-footer">
        <span className="auto-context-status-dot" />
        <span>工作区已连接</span>
      </div>
    </aside>
  );
}

function Sidebar({ compact = false, mobile = false }: { compact?: boolean; mobile?: boolean }) {
  const { t } = useI18n();
  const { pathname } = useLocation();
  return (
    <aside className={cn("sidebar", compact && "compact")}>
      <div className="flex items-center justify-between">
        <Brand />
        {mobile && <Dialog.Close className="icon-control mr-3" aria-label={t("welcome.close")}><X /></Dialog.Close>}
      </div>
      <div className="sidebar-scroll">
        {NAV_GROUPS.map(group => (
          <section key={group.title}>
            <h2>{t(group.title)}</h2>
            <nav aria-label={t(group.title)}>
              {group.paths.map(path => {
                const item = NAV_ITEMS.find(entry => entry.path === path)!;
                const label = item.labelKey ? t(item.labelKey) : item.label;
                return (
                  <NavLink key={path} to={path} end={item.exact} title={compact ? label : undefined}
                    aria-label={label} className="sidebar-link">
                    <item.icon size={18} />
                    <span>{label}</span>
                  </NavLink>
                );
              })}
            </nav>
            {!compact && group.title === "nav.system" && pathname === "/settings" && <SettingsLinks />}
          </section>
        ))}
      </div>
    </aside>
  );
}

function MobileNavigation() {
  const { t } = useI18n();
  const [drawer, setDrawer] = useState(false);

  useEffect(() => {
    const wide = matchMedia("(min-width: 768px)");
    const close = () => setDrawer(false);
    wide.addEventListener("change", close);
    return () => wide.removeEventListener("change", close);
  }, []);

  return (
    <Dialog.Root open={drawer} onOpenChange={setDrawer}>
      <Dialog.Trigger className="icon-control md:hidden" title={t("sidebar.expand")}><Menu /></Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-slate-950/45" />
        <Dialog.Content className="fixed inset-y-0 left-0 z-50 outline-none" aria-describedby={undefined}
          onClick={event => { if ((event.target as Element).closest("a")) setDrawer(false); }}>
          <Dialog.Title className="sr-only">{t("nav.workspace")}</Dialog.Title>
          <Sidebar mobile />
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function Shell({
  theme,
  setTheme,
  toggleTheme,
}: {
  theme: string;
  setTheme: (t: string) => void;
  toggleTheme: () => void;
}) {
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem("sidebar-collapsed") === "true",
  );

  useEffect(() => {
    localStorage.setItem("sidebar-collapsed", String(collapsed));
  }, [collapsed]);

  const { t, toggleLanguage } = useI18n();
  const main = useRef<HTMLElement>(null);
  const group = NAV_GROUPS.find(({ paths }) => paths.some(path => path === location.pathname));
  const page = NAV_ITEMS.find(item => item.path === location.pathname);
  const isSettings = location.pathname === "/settings";
  const isAutoRegister = location.pathname === "/auto-register";
  const settingsSearch = isSettings ? location.search : "";
  const pageTitle = page?.labelKey ? t(page.labelKey) : page?.label;

  useEffect(() => {
    document.title = pageTitle ? `${pageTitle} · FuckGPT` : "FuckGPT";
  }, [pageTitle]);

  useEffect(() => {
    main.current?.scrollTo(0, 0);
  }, [location.pathname, settingsSearch]);

  return (
    <div className="app-shell flex h-dvh overflow-hidden">
      <div className="hidden md:block"><Sidebar compact={collapsed} /></div>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="topbar">
          <MobileNavigation key={location.key} />
          <button className="icon-control max-md:hidden" onClick={() => setCollapsed(!collapsed)}
            aria-expanded={!collapsed} title={collapsed ? t("sidebar.expand") : t("sidebar.collapse")}>
            {collapsed ? <PanelLeft /> : <PanelLeftClose />}
          </button>
          <div className="mx-2 flex min-w-0 items-center gap-2 text-[13px]">
            {group && <span className="hidden items-center gap-2 text-[var(--text-muted)] sm:flex">
              {t(group.title)} <ChevronRight size={14} />
            </span>}
            <span className="truncate font-medium">{pageTitle}</span>
          </div>
          <div className="ml-auto flex items-center gap-1">
            <WelcomeDialog>
              <button className="icon-control" title={t("nav.community")}><MessagesSquare /></button>
            </WelcomeDialog>
            <button className="icon-control" onClick={toggleLanguage} title={t("sidebar.languageToggle")}><Languages /></button>
            <button className="icon-control" onClick={toggleTheme}
              title={theme === "light" ? t("sidebar.theme.followSystem") : theme === "dark" ? t("sidebar.theme.toLight") : t("sidebar.theme.toDark")}>
              {theme === "light" ? <Monitor /> : theme === "dark" ? <Sun /> : <Moon />}
            </button>
          </div>
        </header>
        <div className="flex min-h-0 min-w-0 flex-1">
          {isAutoRegister && <AutoRegisterContextSidebar />}
          <main ref={main} className="min-h-0 min-w-0 flex-1 overflow-auto">
          <div className={cn("workspace", isSettings || location.pathname === "/" ? "max-w-6xl" : "max-w-[1680px]")}>
            {isSettings && <div className={collapsed ? "" : "md:hidden"}><SettingsLinks /></div>}
            {isAutoRegister && <div className="auto-register-mobile-nav md:hidden"><AutoRegisterLinks /></div>}
            <UpdateBanner />
            <Suspense fallback={<p role="status" className="text-sm text-[var(--text-muted)]">{t("common.loading")}</p>}>
              <Routes>
                <Route path="/" element={<Dashboard />} />
                <Route path="/accounts/chatgpt" element={<Accounts />} />
                <Route path="/kakao-pipeline" element={<KakaoPipeline />} />
                <Route path="/mailboxes" element={<MailboxResources />} />
                <Route path="/tasks" element={<TaskHistory />} />
                <Route path="/auto-register" element={<AutoRegisterPage />} />
                <Route path="/workflows" element={<Workflows />} />
                <Route
                  path="/settings"
                  element={<SettingsPage theme={theme} setTheme={setTheme} />}
                />
              </Routes>
            </Suspense>
          </div>
          </main>
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/*  Login                                                              */
/* ------------------------------------------------------------------ */

function LoginScreen({ onLogin }: { onLogin: (token: string) => void }) {
  const { t } = useI18n();
  const [pw, setPw] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError("");
    try {
      const res = await fetch(API + "/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: pw }),
      });
      const data = await res.json();
      if (data.ok) {
        setAuthToken(data.token || "");
        onLogin(data.token || "");
      } else {
        setError(data.error || t("login.passwordError"));
      }
    } catch {
      setError(t("login.requestFailed"));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex h-screen items-center justify-center bg-[var(--bg-base)]">
      <form
        onSubmit={submit}
        className="login-panel w-80 space-y-4 rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-6"
      >
        <Brand />
        <p className="text-sm text-[var(--text-muted)]">{t("login.prompt")}</p>
        <input
          type="password"
          value={pw}
          onChange={(e) => setPw(e.target.value)}
          placeholder={t("login.passwordPlaceholder")}
          autoFocus
          className="control-surface w-full"
        />
        {error && <p className="text-xs text-red-500">{error}</p>}
        <button
          type="submit"
          disabled={loading || !pw}
          className="w-full rounded-lg bg-[var(--accent)] px-4 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[var(--accent-hover)] disabled:opacity-50"
        >
          {loading ? t("login.checking") : t("login.submit")}
        </button>
      </form>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/*  App root                                                           */
/* ------------------------------------------------------------------ */

function AppContent() {
  const { t } = useI18n();
  const [theme, setTheme] = useState(
    () => localStorage.getItem("theme") || "dark",
  );
  const [authState, setAuthState] = useState<
    "loading" | "open" | "locked" | "authed"
  >("loading");

  useEffect(() => {
    const applyTheme = () => {
      let effective = theme;
      if (theme === "system") {
        effective = window.matchMedia("(prefers-color-scheme: light)").matches
          ? "light"
          : "dark";
      }
      document.documentElement.classList.toggle("light", effective === "light");
    };
    applyTheme();
    localStorage.setItem("theme", theme);
    const mq = window.matchMedia("(prefers-color-scheme: light)");
    const handler = () => {
      if (theme === "system") applyTheme();
    };
    mq.addEventListener("change", handler);
    return () => mq.removeEventListener("change", handler);
  }, [theme]);

  useEffect(() => {
    fetch(API + "/auth/check")
      .then((r) => r.json())
      .then((data) => {
        if (!data.required) setAuthState("open");
        else if (getAuthToken()) setAuthState("authed");
        else setAuthState("locked");
      })
      .catch(() => setAuthState("open"));
  }, []);

  const toggleTheme = () =>
    setTheme((c) =>
      c === "dark" ? "light" : c === "light" ? "system" : "dark",
    );

  if (authState === "loading") {
    return (
      <div className="flex h-screen items-center justify-center bg-[var(--bg-base)] text-[var(--text-muted)] text-sm">
        {t("app.loading")}
      </div>
    );
  }
  if (authState === "locked") {
    return <LoginScreen onLogin={() => setAuthState("authed")} />;
  }

  return (
    <BrowserRouter>
      <Shell theme={theme} setTheme={setTheme} toggleTheme={toggleTheme} />
    </BrowserRouter>
  );
}

export default function App() {
  return (
    <I18nProvider>
      <AppContent />
    </I18nProvider>
  );
}
