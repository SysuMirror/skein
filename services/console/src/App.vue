<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  darkTheme,
  dateZhCN,
  zhCN,
  NConfigProvider,
  NDialogProvider,
  NMessageProvider,
  type GlobalThemeOverrides,
} from "naive-ui";
import { ApiError, fetchRouterSessions, type RouterSessionRecord } from "./api";
import { fetchAgentState } from "./coreApi";
import ErrorBar from "./components/ErrorBar.vue";
import { useLiveStore } from "./live";
import { useConsoleStore } from "./store";
import { formatShort } from "./time";

const store = useConsoleStore();
const live = useLiveStore();
const route = useRoute();
const router = useRouter();

const lightOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: "#2563eb",
    primaryColorHover: "#1d4fd8",
    primaryColorPressed: "#1a44c2",
    primaryColorSuppl: "#2563eb",
    infoColor: "#2563eb",
    infoColorHover: "#1d4fd8",
    infoColorPressed: "#1a44c2",
    infoColorSuppl: "#2563eb",
    successColor: "#15803d",
    successColorHover: "#166534",
    successColorPressed: "#14532d",
    successColorSuppl: "#15803d",
    warningColor: "#b45309",
    warningColorHover: "#92400e",
    warningColorPressed: "#78350f",
    warningColorSuppl: "#b45309",
    errorColor: "#d92d20",
    errorColorHover: "#b42318",
    errorColorPressed: "#912018",
    errorColorSuppl: "#d92d20",
    bodyColor: "#f6f6f4",
    cardColor: "#ffffff",
    modalColor: "#ffffff",
    popoverColor: "#ffffff",
    tableColor: "#ffffff",
    tableHeaderColor: "#f2f2ee",
    tableColorHover: "#f0f0ec",
    tableColorStriped: "#fafaf8",
    inputColor: "#ffffff",
    hoverColor: "rgba(37, 99, 235, 0.06)",
    pressedColor: "rgba(37, 99, 235, 0.12)",
    borderColor: "#cfcfc7",
    dividerColor: "#e4e4de",
    borderRadius: "8px",
    borderRadiusSmall: "4px",
    textColorBase: "#17181a",
    textColor1: "#17181a",
    textColor2: "#3e4045",
    textColor3: "#62656b",
    placeholderColor: "#8a8d92",
    iconColor: "#62656b",
    iconColorHover: "#2563eb",
    scrollbarColor: "rgba(23, 24, 26, 0.18)",
    scrollbarColorHover: "rgba(23, 24, 26, 0.3)",
    fontFamily: '"Noto Sans SC", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif',
    fontFamilyMono: '"JetBrains Mono", "Cascadia Mono", "SF Mono", ui-monospace, Consolas, monospace',
    fontSize: "14px",
    fontSizeSmall: "12px",
  },
  Button: {
    borderRadiusTiny: "4px",
    borderRadiusSmall: "4px",
    borderRadiusMedium: "6px",
    borderRadiusLarge: "6px",
    fontWeight: "500",
  },
  Input: {
    borderRadius: "6px",
    color: "#ffffff",
    colorFocus: "#ffffff",
    borderFocus: "1px solid #2563eb",
    boxShadowFocus: "0 0 0 3px #e7eefc",
  },
  Card: { borderRadius: "8px", color: "#ffffff", borderColor: "#e4e4de" },
  Alert: { borderRadius: "8px" },
  Drawer: { borderRadius: "8px" },
  Modal: { borderRadius: "12px" },
  Tag: { borderRadius: "4px" },
};

const darkOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: "#6ea0ff",
    primaryColorHover: "#8fb5ff",
    primaryColorPressed: "#4c84e6",
    primaryColorSuppl: "#6ea0ff",
    infoColor: "#6ea0ff",
    infoColorHover: "#8fb5ff",
    infoColorPressed: "#4c84e6",
    infoColorSuppl: "#6ea0ff",
    successColor: "#4ac26b",
    successColorHover: "#63d383",
    successColorPressed: "#37a857",
    successColorSuppl: "#4ac26b",
    warningColor: "#d9a13b",
    warningColorHover: "#e3b25c",
    warningColorPressed: "#b9862c",
    warningColorSuppl: "#d9a13b",
    errorColor: "#f2584a",
    errorColorHover: "#f5766b",
    errorColorPressed: "#d9402f",
    errorColorSuppl: "#f2584a",
    bodyColor: "#101112",
    cardColor: "#17181a",
    modalColor: "#17181a",
    popoverColor: "#1f2022",
    tableColor: "#17181a",
    tableHeaderColor: "#1f2022",
    tableColorHover: "#202124",
    tableColorStriped: "#141516",
    inputColor: "#17181a",
    hoverColor: "rgba(110, 160, 255, 0.10)",
    pressedColor: "rgba(110, 160, 255, 0.18)",
    borderColor: "#3a3c40",
    dividerColor: "#2a2b2e",
    borderRadius: "8px",
    borderRadiusSmall: "4px",
    textColorBase: "#e8e8e6",
    textColor1: "#e8e8e6",
    textColor2: "#c4c6c8",
    textColor3: "#9a9c9f",
    placeholderColor: "#7c7f83",
    iconColor: "#9a9c9f",
    iconColorHover: "#6ea0ff",
    scrollbarColor: "rgba(255, 255, 255, 0.18)",
    scrollbarColorHover: "rgba(255, 255, 255, 0.3)",
    fontFamily: '"Noto Sans SC", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif',
    fontFamilyMono: '"JetBrains Mono", "Cascadia Mono", "SF Mono", ui-monospace, Consolas, monospace',
    fontSize: "14px",
    fontSizeSmall: "12px",
  },
  Button: {
    borderRadiusTiny: "4px",
    borderRadiusSmall: "4px",
    borderRadiusMedium: "6px",
    borderRadiusLarge: "6px",
    fontWeight: "500",
  },
  Input: {
    borderRadius: "6px",
    color: "#17181a",
    colorFocus: "#17181a",
    borderFocus: "1px solid #6ea0ff",
    boxShadowFocus: "0 0 0 3px rgba(110, 160, 255, 0.18)",
  },
  Card: { borderRadius: "8px", color: "#17181a", borderColor: "#2a2b2e" },
  Alert: { borderRadius: "8px" },
  Drawer: { borderRadius: "8px" },
  Modal: { borderRadius: "12px" },
  Tag: { borderRadius: "4px" },
};

// 导航只显示当前账号用得上的入口；服务端仍会再判一次权限
const coreAvailable = ref(true);

async function probeCore() {
  if (!store.connected) return;
  try {
    await fetchAgentState();
    coreAvailable.value = true;
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) coreAvailable.value = false;
  }
}

const navItems = computed(() =>
  [
    { label: "今日", key: "/inbox", show: true },
    { label: "工单", key: "/tickets", show: true },
    { label: "超级代理", key: "/core", show: coreAvailable.value },
    { label: "运行", key: "/fleet", show: true },
  ].filter((item) => item.show),
);

const CORE_NAV = [
  { label: "对话", key: "/core/chat" },
  { label: "工作项", key: "/core/works" },
  { label: "记忆", key: "/core/memories" },
  { label: "流水", key: "/core/activity" },
];

const RUNS_NAV = computed(() =>
  [
    { label: "总览", key: "/fleet", show: true },
    { label: "节点", key: "/nodes", show: true },
    { label: "Worker", key: "/workers", show: true },
    { label: "事件", key: "/events", show: true },
    { label: "模型调用", key: "/calls", show: true },
    { label: "信号", key: "/signals", show: true },
    { label: "连接器", key: "/connectors", show: store.can("connector.manage") },
  ].filter((item) => item.show),
);

const sessions = ref<RouterSessionRecord[]>([]);
let sessionsTimer: number | undefined;

function sessionTitle(item: RouterSessionRecord): string {
  const text = (item.first_user || item.summary || "").trim().replace(/\s+/g, " ");
  return text.length > 60 ? `${text.slice(0, 60)}…` : text || "新会话";
}

async function loadSessions() {
  if (!store.connected) return;
  try {
    const body = await fetchRouterSessions();
    sessions.value = body.sessions;
  } catch {
    // 会话列表只是导航辅助，失败不打扰主流程
  }
}

const sidebarCollapsed = ref(localStorage.getItem("skein.sidebar") === "collapsed");

const isDark = ref(document.documentElement.dataset.theme === "dark");
watch(isDark, (value) => {
  document.documentElement.dataset.theme = value ? "dark" : "light";
  localStorage.setItem("skein.theme", value ? "dark" : "light");
});

function toggleTheme() {
  isDark.value = !isDark.value;
}

function toggleSidebar() {
  sidebarCollapsed.value = !sidebarCollapsed.value;
  localStorage.setItem("skein.sidebar", sidebarCollapsed.value ? "collapsed" : "expanded");
}

const userInitial = computed(() => {
  const name = store.user?.name || store.user?.email || "";
  return name ? name.slice(0, 1).toUpperCase() : "·";
});

const booting = computed(() => !store.booted);

const landing = computed(() => store.booted && !store.connected && route.path !== "/about");
const publicAbout = computed(() => store.booted && !store.connected && route.path === "/about");
const landingStatus = computed(() =>
  store.authDown ? "身份服务不可用" : store.error ? "连接异常" : "控制面在线",
);
const landingStatusDown = computed(() => store.authDown || Boolean(store.error));

// 503 from the external auth service: keep the last known identity and show a banner.
const degraded = computed(() => store.booted && store.authDown && store.user != null);

async function applyLogout() {
  await store.logout();
}

const feedLabel = computed(() => {
  if (!store.connected) return "未连接";
  if (live.state === "open") return "实时";
  if (live.state === "connecting") return "连接中";
  return "轮询";
});

watch(
  () => store.connected,
  (connected) => {
    if (connected) live.start();
    else live.stop();
  },
  { immediate: true },
);

const section = computed<"runs" | "core" | null>(() => {
  if (route.path === "/core" || route.path.startsWith("/core/")) return "core";
  const roots = ["/fleet", "/nodes", "/workers", "/events", "/calls", "/signals", "/connectors"];
  if (roots.some((root) => route.path === root || route.path.startsWith(`${root}/`))) {
    return "runs";
  }
  return null;
});

function navActive(key: string) {
  if (key === "/fleet") return section.value === "runs";
  return route.path === key || route.path.startsWith(`${key}/`);
}

function subnavActive(key: string) {
  return route.path === key || route.path.startsWith(`${key}/`);
}

function openNav(key: string) {
  void router.push(key);
}

onMounted(() => {
  void store.refresh().then(() => {
    loadSessions();
    void probeCore();
  });
  sessionsTimer = window.setInterval(() => void loadSessions(), 30000);
});

onBeforeUnmount(() => {
  if (sessionsTimer !== undefined) window.clearInterval(sessionsTimer);
});

watch(
  () => route.path,
  () => {
    if (store.connected) {
      void loadSessions();
      void probeCore();
    }
  },
);
</script>

<template>
  <n-config-provider
    class="app-root"
    :theme="isDark ? darkTheme : null"
    :theme-overrides="isDark ? darkOverrides : lightOverrides"
    :locale="zhCN"
    :date-locale="dateZhCN"
  >
    <n-message-provider>
      <n-dialog-provider>
        <div v-if="booting" class="boot" role="status" aria-live="polite">
          <span class="boot__dot" aria-hidden="true"></span>
          <span>正在连接控制面…</span>
        </div>

        <div v-else-if="landing" class="landing">
          <section class="landing__card">
            <div class="landing__brand">
              <span class="landing__logo" aria-hidden="true">雁</span>
              <h1 class="landing__name">雁阵</h1>
            </div>
            <p class="landing__pitch">把真实用户反馈，变成可验收的修复。</p>
            <p class="landing__copy">
              登录、身份与角色由部署方的系统负责。Skein 只接收一个已认证的人，
              把工单派给隔离的 Worker，并在人的验收前停下。
            </p>
            <div class="landing__status" :class="{ 'is-down': landingStatusDown }">
              <span class="landing__dot" aria-hidden="true"></span>
              <span>{{ landingStatus }}</span>
              <span v-if="store.authProvider" class="landing__provider mono">
                {{ store.authProvider }}
              </span>
            </div>
            <a v-if="store.authLoginUrl" class="landing__enter" :href="store.authLoginUrl">
              使用外部账号登录
            </a>
            <p v-else-if="store.authProvider" class="landing__hint">
              登录由部署方的
              <span class="mono">{{ store.authProvider }}</span>
              鉴权处理；完成登录后刷新此页。
            </p>
            <p v-else class="landing__hint">
              尚未配置登录鉴权。请让部署方设置
              <span class="mono">SKEIN_AUTH_PROVIDER</span>。
            </p>
            <p v-if="store.authDown" class="landing__error" role="status">
              鉴权服务暂时不可用，稍后再试
            </p>
            <p v-else-if="store.error" class="landing__error" role="alert">
              {{ store.error }}
            </p>
            <div class="landing__foot">
              <router-link to="/about" class="landing__about">这是什么？</router-link>
              <span>身份由外部系统签发</span>
            </div>
          </section>
        </div>

        <div v-else-if="publicAbout" class="public-page">
          <main class="main">
            <router-view />
          </main>
        </div>

        <div v-else class="shell">
          <aside
            class="sidebar"
            :class="{ 'sidebar--collapsed': sidebarCollapsed }"
            aria-label="主导航"
          >
            <div class="sidebar__brand">
              <span class="sidebar__logo" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M2.2 10.4 5.4 7l3.2 3.4" />
                  <path d="M7.6 6.1 10.4 3.4l3.3 2.7" />
                </svg>
              </span>
              <span class="sidebar__name">雁阵</span>
              <span
                class="sidebar__dot sidebar__brand-dot"
                :class="{
                  live: store.connected && live.state === 'open',
                  warn: store.connected && live.state !== 'open',
                }"
                :title="feedLabel"
                aria-hidden="true"
              ></span>
              <button
                type="button"
                class="sidebar__theme"
                :title="isDark ? '切换到浅色' : '切换到深色'"
                @click="toggleTheme"
              >
                <svg v-if="isDark" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true">
                  <circle cx="8" cy="8" r="3.2" />
                  <path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1" />
                </svg>
                <svg v-else width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M13.5 9.6A5.8 5.8 0 0 1 6.4 2.5a5.8 5.8 0 1 0 7.1 7.1z" />
                </svg>
              </button>
              <button
                type="button"
                class="sidebar__collapse"
                :title="sidebarCollapsed ? '展开侧栏' : '收起侧栏'"
                @click="toggleSidebar"
              >
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M9.5 3.5 5 8l4.5 4.5" />
                </svg>
              </button>
            </div>
            <div class="sidebar__actions">
              <button type="button" class="sidebar__item" title="新建会话" @click="router.push('/agent')">
                <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M11.1 2.9a1.4 1.4 0 0 1 2 2l-6.6 6.6-2.7.7.7-2.7 6.6-6.6z" />
                  <path d="M2.75 13.25h10.5" />
                </svg>
                <span class="sidebar__label">新建会话</span>
              </button>
            </div>
            <nav class="sidebar__nav">
              <button
                v-for="item in navItems"
                :key="item.key"
                type="button"
                class="sidebar__item"
                :class="{ active: navActive(item.key) }"
                :aria-current="navActive(item.key) ? 'page' : undefined"
                :title="item.label"
                @click="openNav(item.key)"
              >
                <svg v-if="item.key === '/inbox'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <rect x="2.5" y="3.25" width="11" height="10.25" rx="1.5" />
                  <path d="M2.5 6.5h11M5.25 2.25v2.25M10.75 2.25v2.25" />
                </svg>
                <svg v-else-if="item.key === '/agent'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M3 3.5h10a1.25 1.25 0 0 1 1.25 1.25v5.1A1.25 1.25 0 0 1 13 11.1H7.1L4.2 13.4V11.1H3A1.25 1.25 0 0 1 1.75 9.85v-5.1A1.25 1.25 0 0 1 3 3.5z" />
                </svg>
                <svg v-else-if="item.key === '/core'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M8 1.9 13.2 4.9v6.2L8 14.1l-5.2-3V4.9L8 1.9z" />
                  <path d="M8 5.1v5.8M5.5 6.6l5 2.8M10.5 6.6l-5 2.8" />
                </svg>
                <svg v-else-if="item.key === '/tickets'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M4.25 2.5h5.1L12.75 6v7.25a.75.75 0 0 1-.75.75H4.25a.75.75 0 0 1-.75-.75V3.25a.75.75 0 0 1 .75-.75z" />
                  <path d="M9.25 2.6V6h3.4M5.75 8.75h4.5M5.75 11h3" />
                </svg>
                <svg v-else width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <rect x="2.25" y="2.25" width="4.6" height="4.6" rx="1" />
                  <rect x="9.15" y="2.25" width="4.6" height="4.6" rx="1" />
                  <rect x="2.25" y="9.15" width="4.6" height="4.6" rx="1" />
                  <rect x="9.15" y="9.15" width="4.6" height="4.6" rx="1" />
                </svg>
                <span class="sidebar__label">{{ item.label }}</span>
              </button>
              <template v-if="store.can('router.chat')">
                <div class="sidebar__group">
                  <span>对话</span>
                  <span>{{ sessions.length }}</span>
                </div>
                <button
                  v-for="item in sessions"
                  :key="item.id"
                  type="button"
                  class="sidebar__ticket"
                  :class="{ active: route.path === '/agent/' + item.id }"
                  :aria-current="route.path === '/agent/' + item.id ? 'page' : undefined"
                  :title="sessionTitle(item)"
                  @click="router.push('/agent/' + item.id)"
                >
                  <span class="sidebar__ticket-title">{{ sessionTitle(item) }}</span>
                  <span class="sidebar__ticket-code">{{ formatShort(item.updated_at) }}</span>
                </button>
                <p v-if="!sessions.length" class="sidebar__group sidebar__group--empty">还没有会话</p>
              </template>
            </nav>
            <div class="sidebar__foot">
              <div v-if="store.user" class="sidebar__user" :title="store.user.name || store.user.email">
                <span class="sidebar__avatar" aria-hidden="true">{{ userInitial }}</span>
                <span class="sidebar__user-name">{{ store.user.name || store.user.email }}</span>
                <span
                  v-if="store.roleLabel && store.roleLabel !== (store.user.name || store.user.email)"
                  class="sidebar__role"
                >{{ store.roleLabel }}</span>
                <button type="button" class="sidebar__link sidebar__out" title="退出" @click="applyLogout">
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <path d="M6.25 2.75H4a1.25 1.25 0 0 0-1.25 1.25v8A1.25 1.25 0 0 0 4 13.25h2.25M10.25 5.5 12.75 8l-2.5 2.5M12.5 8H6" />
                  </svg>
                </button>
              </div>
            </div>
          </aside>
          <main class="main">
            <nav v-if="section === 'runs'" class="runs-tabs" aria-label="运行分区">
              <button
                v-for="item in RUNS_NAV"
                :key="item.key"
                type="button"
                class="runs-tabs__item"
                :class="{ active: subnavActive(item.key) }"
                :aria-current="subnavActive(item.key) ? 'page' : undefined"
                @click="openNav(item.key)"
              >
                {{ item.label }}
              </button>
            </nav>
            <nav v-else-if="section === 'core'" class="runs-tabs" aria-label="超级代理分区">
              <button
                v-for="item in CORE_NAV"
                :key="item.key"
                type="button"
                class="runs-tabs__item"
                :class="{ active: subnavActive(item.key) }"
                :aria-current="subnavActive(item.key) ? 'page' : undefined"
                @click="openNav(item.key)"
              >
                {{ item.label }}
              </button>
            </nav>
            <error-bar
              v-if="degraded"
              message="鉴权服务暂时不可用，已保留上次身份"
              @retry="store.refresh()"
            />
            <error-bar v-if="store.error" :message="store.error" @retry="store.refresh()" />
            <router-view />
          </main>
        </div>
      </n-dialog-provider>
    </n-message-provider>
  </n-config-provider>
</template>
