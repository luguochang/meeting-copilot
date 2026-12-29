import "./navigationBadge.css";
import {
  LayoutDashboard,
  Library,
  Moon,
  NotebookPen,
  PackageCheck,
  PanelLeftClose,
  PanelLeftOpen,
  ShieldCheck,
  Sun,
  Video,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useState } from "react";
import { UserGuideLauncher } from "../features/onboarding/UserGuideDialog";
import { BrandMark } from "./BrandMark";

type NavigationPage = "meetings" | "live" | "notes" | "knowledge" | "capabilities";

interface ProductNavigationProps {
  active: NavigationPage;
  onOpenMeetings?: () => void;
  onOpenNotes?: () => void;
  onOpenKnowledge?: () => void;
  onOpenCapabilities?: () => void;
  activeMeeting?: ActiveMeetingNavigation | null;
  onOpenActiveMeeting?: () => void;
}

export interface ActiveMeetingNavigation {
  meetingId: string;
  state: "capturing" | "paused" | "reconnecting" | "external" | "recoverable";
  elapsedMs: number | null;
}

interface NavigationItemProps {
  active: boolean;
  label: string;
  icon: LucideIcon;
  onClick?: () => void;
}

type NavigationTheme = "light" | "dark";

function readNavigationTheme(): NavigationTheme {
  try {
    return window.localStorage.getItem("meeting-copilot-navigation-theme") === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

function readNavigationCollapsed(active: NavigationPage): boolean {
  try {
    const saved = window.localStorage.getItem(active === "live" ? "meeting-copilot-live-navigation-collapsed" : "meeting-copilot-navigation-collapsed");
    return saved === null ? active === "live" : saved === "true";
  } catch {
    return active === "live";
  }
}

function NavigationItem({ active, label, icon: Icon, onClick }: NavigationItemProps) {
  const className = `product-nav-item${active ? " is-active" : ""}`;
  const content = (
    <>
      <Icon size={21} strokeWidth={1.8} aria-hidden="true" />
      <span className="sr-only">{label}{active ? "，当前页面" : ""}</span>
      <span className="product-nav-label" aria-hidden="true">{label}</span>
    </>
  );

  if (active && !onClick) {
    return (
      <div className={className} aria-current="page" data-tooltip={label}>
        {content}
      </div>
    );
  }

  return (
    <button
      className={className}
      type="button"
      onClick={onClick}
      aria-current={active ? "page" : undefined}
      aria-label={label}
      data-tooltip={label}
    >
      {content}
    </button>
  );
}

function formatElapsed(milliseconds: number | null): string | null {
  if (milliseconds === null) return null;
  const seconds = Math.max(0, Math.floor(milliseconds / 1_000));
  const hours = Math.floor(seconds / 3_600);
  const minutes = Math.floor((seconds % 3_600) / 60);
  const remainder = seconds % 60;
  return hours
    ? `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(remainder).padStart(2, "0")}`
    : `${String(minutes).padStart(2, "0")}:${String(remainder).padStart(2, "0")}`;
}

function activeMeetingLabel(activeMeeting: ActiveMeetingNavigation): string {
  const elapsed = formatElapsed(activeMeeting.elapsedMs);
  const prefix = activeMeeting.state === "paused"
    ? "会议已暂停"
    : activeMeeting.state === "reconnecting"
      ? "会议重连中"
      : activeMeeting.state === "external"
        ? "另一窗口录音"
      : activeMeeting.state === "recoverable"
        ? "会议待恢复"
        : "正在会议";
  return elapsed ? `${prefix} · ${elapsed}` : prefix;
}

export function ProductNavigation(props: ProductNavigationProps) {
  return <ProductNavigationBody key={props.active === "live" ? "live" : "workspace"} {...props} />;
}

function ProductNavigationBody({
  active,
  onOpenMeetings,
  onOpenNotes,
  onOpenKnowledge,
  onOpenCapabilities,
  activeMeeting,
  onOpenActiveMeeting,
}: ProductNavigationProps) {
  const [theme, setTheme] = useState<NavigationTheme>(readNavigationTheme);
  const [collapsed, setCollapsed] = useState(() => readNavigationCollapsed(active));

  useEffect(() => {
    try {
      window.localStorage.setItem("meeting-copilot-navigation-theme", theme);
    } catch {
      // The navigation still works when browser storage is unavailable.
    }
  }, [theme]);

  useEffect(() => {
    try {
      window.localStorage.setItem(active === "live" ? "meeting-copilot-live-navigation-collapsed" : "meeting-copilot-navigation-collapsed", String(collapsed));
    } catch {
      // The navigation still works when browser storage is unavailable.
    }
  }, [active, collapsed]);

  return (
    <aside
      className={`product-navigation product-navigation--${active} product-navigation--${theme}${collapsed ? " is-collapsed" : ""}`}
      aria-label="产品导航"
      data-theme={theme}
      data-collapsed={collapsed ? "true" : "false"}
    >
      <div className="product-nav-brand">
        <BrandMark size="navigation" tone={theme === "dark" ? "white" : "color"} />
        <div className="product-nav-brand-copy" aria-hidden="true">
          <strong>言迹 <small>Talktrace</small></strong>
          <span>本地会议工作台</span>
        </div>
        <span className="sr-only">言迹 Talktrace 本地会议工作台</span>
      </div>

      <nav className="product-nav-primary" aria-label="主要模块">
        <NavigationItem
          active={active === "meetings"}
          label="会议记录"
          icon={LayoutDashboard}
          onClick={active === "meetings" ? undefined : onOpenMeetings}
        />
        {activeMeeting ? (
          <NavigationItem
            active={active === "live"}
            label={activeMeetingLabel(activeMeeting)}
            icon={Video}
            onClick={active === "live" ? undefined : onOpenActiveMeeting}
          />
        ) : active === "live" ? (
          <NavigationItem active label="会议详情" icon={Video} />
        ) : null}
        <NavigationItem
          active={active === "notes"}
          label="笔记"
          icon={NotebookPen}
          onClick={active === "notes" ? undefined : onOpenNotes}
        />
        <NavigationItem
          active={active === "knowledge"}
          label="资料库"
          icon={Library}
          onClick={active === "knowledge" ? undefined : onOpenKnowledge}
        />
        <NavigationItem
          active={active === "capabilities"}
          label="离线能力"
          icon={PackageCheck}
          onClick={active === "capabilities" ? undefined : onOpenCapabilities}
        />
      </nav>

      <div className="product-nav-controls" aria-label="侧栏显示设置">
        <UserGuideLauncher />
        <button
          className="product-nav-control"
          type="button"
          onClick={() => setTheme((current) => current === "light" ? "dark" : "light")}
          aria-label={theme === "light" ? "切换为深色侧栏" : "切换为浅色侧栏"}
          title={theme === "light" ? "深色侧栏" : "浅色侧栏"}
        >
          {theme === "light" ? <Moon size={17} aria-hidden="true" /> : <Sun size={17} aria-hidden="true" />}
          <span className="product-nav-control-label">{theme === "light" ? "深色侧栏" : "浅色侧栏"}</span>
        </button>
        <button
          className="product-nav-control"
          type="button"
          onClick={() => setCollapsed((current) => !current)}
          aria-label={collapsed ? "展开侧栏" : "收起侧栏为图标"}
          title={collapsed ? "展开侧栏" : "收起侧栏"}
          aria-expanded={!collapsed}
        >
          {collapsed ? <PanelLeftOpen size={17} aria-hidden="true" /> : <PanelLeftClose size={17} aria-hidden="true" />}
          <span className="product-nav-control-label">{collapsed ? "展开侧栏" : "收起侧栏"}</span>
        </button>
      </div>

      <section className="local-privacy-badge" aria-label="本地数据说明"
        title="录音默认留在本机。启用远程 AI 后会发送分析所需文字。">
        <ShieldCheck size={15} aria-hidden="true" />
        {!collapsed && <span>录音保存在本机</span>}
      </section>

      <div className="product-nav-user" aria-label="本地工作区，单用户模式">
        <span className="product-nav-avatar" aria-hidden="true">本</span>
        <div>
          <strong>本地工作区</strong>
          <span><i aria-hidden="true" />单用户模式</span>
        </div>
      </div>
    </aside>
  );
}
