<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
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
import ErrorBar from "./components/ErrorBar.vue";
import { useConsoleStore } from "./store";

const store = useConsoleStore();
const route = useRoute();
const router = useRouter();

const lightOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: "#4f46e5",
    primaryColorHover: "#4338ca",
    primaryColorPressed: "#3730a3",
    primaryColorSuppl: "#4f46e5",
    infoColor: "#4f46e5",
    infoColorHover: "#4338ca",
    infoColorPressed: "#3730a3",
    infoColorSuppl: "#4f46e5",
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
    bodyColor: "#f5f5f3",
    cardColor: "#ffffff",
    modalColor: "#ffffff",
    popoverColor: "#ffffff",
    borderColor: "#d0d0c9",
    dividerColor: "#e6e6e1",
    borderRadius: "8px",
    borderRadiusSmall: "6px",
    textColorBase: "#16171a",
    textColor1: "#16171a",
    textColor2: "#3d4047",
    textColor3: "#696d76",
    placeholderColor: "#9a9da6",
    fontFamily:
      '"Noto Sans SC", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif',
    fontFamilyMono: '"JetBrains Mono", "Cascadia Code", "SF Mono", ui-monospace, Consolas, monospace',
    fontSize: "14px",
    fontSizeSmall: "12px",
  },
  Button: { borderRadiusTiny: "4px", borderRadiusSmall: "6px", borderRadiusMedium: "6px", fontWeight: "500" },
  Dialog: { borderRadius: "14px" },
  Modal: { borderRadius: "14px" },
};

const darkOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: "#a5b4fc",
    primaryColorHover: "#c7d2fe",
    primaryColorPressed: "#818cf8",
    primaryColorSuppl: "#a5b4fc",
    infoColor: "#a5b4fc",
    infoColorHover: "#c7d2fe",
    infoColorPressed: "#818cf8",
    infoColorSuppl: "#a5b4fc",
    successColor: "#4ade80",
    successColorHover: "#6ee7a0",
    successColorPressed: "#22c55e",
    successColorSuppl: "#4ade80",
    warningColor: "#fbbf24",
    warningColorHover: "#fcd34d",
    warningColorPressed: "#f59e0b",
    warningColorSuppl: "#fbbf24",
    errorColor: "#fb7185",
    errorColorHover: "#fda4af",
    errorColorPressed: "#f43f5e",
    errorColorSuppl: "#fb7185",
    bodyColor: "#0e0f12",
    cardColor: "#16181e",
    modalColor: "#16181e",
    popoverColor: "#1d2028",
    borderColor: "#373c49",
    dividerColor: "#262a33",
    borderRadius: "8px",
    borderRadiusSmall: "6px",
    textColorBase: "#eceef4",
    textColor1: "#eceef4",
    textColor2: "#c7cbd6",
    textColor3: "#9aa0ae",
    placeholderColor: "#6d7382",
    fontFamily:
      '"Noto Sans SC", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif',
    fontFamilyMono: '"JetBrains Mono", "Cascadia Code", "SF Mono", ui-monospace, Consolas, monospace',
    fontSize: "14px",
    fontSizeSmall: "12px",
  },
  Button: { borderRadiusTiny: "4px", borderRadiusSmall: "6px", borderRadiusMedium: "6px", fontWeight: "500" },
  Dialog: { borderRadius: "14px" },
  Modal: { borderRadius: "14px" },
};

const NAV = [
  { label: "对话", key: "/chat", icon: "chat" },
  { label: "工作项", key: "/works", icon: "works" },
  { label: "记忆", key: "/memories", icon: "memory" },
  { label: "流水", key: "/activity", icon: "activity" },
];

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

function navActive(key: string) {
  return route.path === key || route.path.startsWith(`${key}/`);
}

function openNav(key: string) {
  void router.push(key);
}

async function applyLogout() {
  await store.logout();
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
const degraded = computed(() => store.booted && store.authDown && store.user != null);

onMounted(() => {
  void store.refresh();
});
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
              <span class="brand-mark brand-mark--lg" aria-hidden="true">
                <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M3.5 15.5 8.2 10.6l4.8 5" />
                  <path d="M10.6 9.2 15 5.2l5 4" />
                  <path d="M5 19.5h14" />
                </svg>
              </span>
              <div>
                <h1 class="landing__name">雁阵</h1>
                <p class="landing__kicker">Skein · Super Agent 控制面</p>
              </div>
            </div>
            <p class="landing__pitch">把一件事交给经理，方案、实施与验收都留下记录。</p>
            <p class="landing__copy">
              Router 在对话里接活，路由到项目会话，再让员工在隔离的 worktree 里干活；
              方案与提交都停在你的验收前，待办会主动推给你。
            </p>
            <div class="landing__status" :class="{ 'is-down': landingStatusDown }">
              <span class="landing__dot" aria-hidden="true"></span>
              <span>{{ landingStatus }}</span>
              <span v-if="store.authProvider" class="mono">{{ store.authProvider }}</span>
            </div>
            <a v-if="store.authLoginUrl" class="landing__enter" :href="store.authLoginUrl">
              使用外部账号登录
            </a>
            <p v-else-if="store.authProvider" class="landing__hint">
              登录由部署方的 <span class="mono">{{ store.authProvider }}</span> 鉴权处理；完成登录后刷新此页。
            </p>
            <p v-else class="landing__hint">
              尚未配置登录鉴权。请让部署方设置 <span class="mono">SKEIN_AUTH_PROVIDER</span>。
            </p>
            <p v-if="store.authDown" class="landing__error" role="status">鉴权服务暂时不可用，稍后再试</p>
            <p v-else-if="store.error" class="landing__error" role="alert">{{ store.error }}</p>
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

        <div v-else class="shell" :class="{ 'shell--collapsed': sidebarCollapsed }">
          <aside class="sidebar" aria-label="主导航">
            <div class="sidebar__brand">
              <span class="brand-mark" aria-hidden="true">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M3.5 15.5 8.2 10.6l4.8 5" />
                  <path d="M10.6 9.2 15 5.2l5 4" />
                  <path d="M5 19.5h14" />
                </svg>
              </span>
              <span class="sidebar__name">雁阵</span>
              <span class="sidebar__tag">工作台</span>
              <button
                type="button"
                class="sidebar__icon-btn sidebar__collapse"
                :title="sidebarCollapsed ? '展开侧栏' : '收起侧栏'"
                @click="toggleSidebar"
              >
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M9.5 3.5 5 8l4.5 4.5" />
                </svg>
              </button>
            </div>

            <nav class="sidebar__nav">
              <button
                v-for="item in NAV"
                :key="item.key"
                type="button"
                class="sidebar__item"
                :class="{ active: navActive(item.key) }"
                :aria-current="navActive(item.key) ? 'page' : undefined"
                :title="item.label"
                @click="openNav(item.key)"
              >
                <svg v-if="item.icon === 'chat'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M3 3.5h10a1.25 1.25 0 0 1 1.25 1.25v5.1A1.25 1.25 0 0 1 13 11.1H7.1L4.2 13.4V11.1H3A1.25 1.25 0 0 1 1.75 9.85v-5.1A1.25 1.25 0 0 1 3 3.5z" />
                </svg>
                <svg v-else-if="item.icon === 'works'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <rect x="2.25" y="2.75" width="11.5" height="10.5" rx="1.75" />
                  <path d="M5.2 6.1h5.6M5.2 8.6h5.6M5.2 11.1h3.2" />
                </svg>
                <svg v-else-if="item.icon === 'memory'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M8 2.2 9.4 5.9l3.8 1.4-3.8 1.4L8 12.4 6.6 8.7 2.8 7.3l3.8-1.4L8 2.2z" />
                  <path d="M12.6 10.8l.6 1.5 1.5.6-1.5.6-.6 1.5-.6-1.5-1.5-.6 1.5-.6.6-1.5z" />
                </svg>
                <svg v-else width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M1.75 8h2.4l1.6-4.4 2.9 8.8 1.7-4.4h3.9" />
                </svg>
                <span class="sidebar__label">{{ item.label }}</span>
              </button>
            </nav>

            <div class="sidebar__foot">
              <button type="button" class="sidebar__item sidebar__about" :class="{ active: route.path === '/about' }" title="这是什么" @click="openNav('/about')">
                <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <circle cx="8" cy="8" r="5.75" />
                  <path d="M8 7.2v3.6M8 5.1v.1" />
                </svg>
                <span class="sidebar__label">这是什么</span>
              </button>
              <button type="button" class="sidebar__item" :title="isDark ? '切换到浅色' : '切换到深色'" @click="toggleTheme">
                <svg v-if="isDark" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true">
                  <circle cx="8" cy="8" r="3.2" />
                  <path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1" />
                </svg>
                <svg v-else width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M13.5 9.6A5.8 5.8 0 0 1 6.4 2.5a5.8 5.8 0 1 0 7.1 7.1z" />
                </svg>
                <span class="sidebar__label">{{ isDark ? "浅色外观" : "深色外观" }}</span>
              </button>
              <div v-if="store.user" class="sidebar__user" :title="store.user.name || store.user.email">
                <span class="sidebar__avatar" aria-hidden="true">{{ userInitial }}</span>
                <span class="sidebar__user-meta">
                  <span class="sidebar__user-name">{{ store.user.name || store.user.email }}</span>
                  <span v-if="store.roleLabel" class="sidebar__role">{{ store.roleLabel }}</span>
                </span>
                <button type="button" class="sidebar__icon-btn" title="退出" @click="applyLogout">
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <path d="M6.25 2.75H4a1.25 1.25 0 0 0-1.25 1.25v8A1.25 1.25 0 0 0 4 13.25h2.25M10.25 5.5 12.75 8l-2.5 2.5M12.5 8H6" />
                  </svg>
                </button>
              </div>
            </div>
          </aside>
          <main class="main">
            <ErrorBar v-if="degraded" message="鉴权服务暂时不可用，已保留上次身份" @retry="store.refresh()" />
            <ErrorBar v-if="store.error" :message="store.error" @retry="store.refresh()" />
            <router-view />
          </main>
        </div>
      </n-dialog-provider>
    </n-message-provider>
  </n-config-provider>
</template>

<style scoped>
.app-root {
  height: 100%;
}

.boot {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  height: 100vh;
  color: var(--muted);
  font-size: 13px;
}

.boot__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--accent);
  animation: pulse 1.2s ease-in-out infinite;
}

@keyframes pulse {
  0%,
  100% {
    opacity: 0.35;
    transform: scale(0.85);
  }
  50% {
    opacity: 1;
    transform: scale(1);
  }
}

/* ---------- 登录落地页 ---------- */

.landing {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: 24px;
  background:
    radial-gradient(60% 50% at 50% 0%, color-mix(in srgb, var(--accent) 10%, transparent), transparent 70%),
    var(--bg);
}

.landing__card {
  width: 100%;
  max-width: 440px;
  padding: 30px 30px 22px;
  border: 1px solid var(--line);
  border-radius: 18px;
  background: var(--bg-elevated);
  box-shadow: var(--shadow-2);
}

.landing__brand {
  display: flex;
  align-items: center;
  gap: 12px;
}

.brand-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex: 0 0 auto;
  border-radius: 9px;
  background: linear-gradient(135deg, var(--accent), var(--violet));
  color: #fff;
}

.brand-mark--lg {
  width: 46px;
  height: 46px;
  border-radius: 14px;
}

.landing__name {
  margin: 0;
  color: var(--text);
  font-size: 20px;
  font-weight: 700;
  letter-spacing: 0.02em;
}

.landing__kicker {
  margin: 2px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.landing__pitch {
  margin: 20px 0 0;
  color: var(--text);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.55;
}

.landing__copy {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.landing__status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin-top: 20px;
  padding: 4px 12px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 12px;
}

.landing__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok);
}

.landing__status.is-down .landing__dot {
  background: var(--bad);
}

.landing__enter {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-top: 16px;
  padding: 9px 20px;
  border-radius: 9px;
  background: var(--accent);
  color: #fff;
  font-size: 13.5px;
  font-weight: 600;
  text-decoration: none;
  transition: background 0.12s ease;
}

.landing__enter:hover {
  background: var(--accent-hover);
  text-decoration: none;
}

.landing__hint {
  margin: 16px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.65;
}

.landing__error {
  margin: 12px 0 0;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--bad-soft);
  color: var(--bad);
  font-size: 12.5px;
}

.landing__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 22px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
  color: var(--faint);
  font-size: 12px;
}

.landing__about {
  color: var(--muted);
}

/* ---------- 壳 ---------- */

.shell {
  display: flex;
  height: 100vh;
  overflow: hidden;
}

.public-page {
  height: 100vh;
  overflow: auto;
}

.sidebar {
  flex: 0 0 236px;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--line);
  background: var(--bg-elevated);
  transition: flex-basis 0.16s ease;
}

.sidebar__brand {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 14px 14px 10px;
}

.sidebar__name {
  color: var(--text);
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 0.02em;
}

.sidebar__tag {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
}

.sidebar__icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--muted);
  cursor: pointer;
  transition: background 0.12s ease, color 0.12s ease;
}

.sidebar__icon-btn:hover {
  background: var(--bg-sunken);
  color: var(--text);
}

.sidebar__collapse {
  margin-left: auto;
}

.sidebar__nav {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 10px;
  min-height: 0;
  overflow: auto;
}

.sidebar__item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  height: 36px;
  padding: 0 10px;
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--muted);
  font: 500 13px/1.4 var(--sans);
  text-align: left;
  cursor: pointer;
  transition: background 0.12s ease, color 0.12s ease;
}

.sidebar__item:hover,
.sidebar__item:focus-visible {
  background: var(--bg-sunken);
  color: var(--text);
}

.sidebar__item.active {
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.sidebar__item svg {
  flex: 0 0 auto;
}

.sidebar__label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sidebar__foot {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px 12px;
  border-top: 1px solid var(--line);
}

.sidebar__user {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 4px 0;
  margin-top: 4px;
}

.sidebar__avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  flex: 0 0 auto;
  border-radius: 8px;
  background: var(--bg-sunken);
  color: var(--text);
  font-size: 12px;
  font-weight: 600;
}

.sidebar__user-meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1 1 auto;
}

.sidebar__user-name {
  overflow: hidden;
  color: var(--text);
  font-size: 12.5px;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sidebar__role {
  color: var(--faint);
  font-size: 11px;
}

.shell--collapsed .sidebar {
  flex-basis: 58px;
}

.shell--collapsed .sidebar__name,
.shell--collapsed .sidebar__tag,
.shell--collapsed .sidebar__label,
.shell--collapsed .sidebar__user-meta {
  display: none;
}

.shell--collapsed .sidebar__brand {
  justify-content: center;
  padding: 14px 0 10px;
}

.shell--collapsed .sidebar__collapse {
  display: none;
}

.shell--collapsed .sidebar__item {
  justify-content: center;
  padding: 0;
}

.shell--collapsed .sidebar__user {
  justify-content: center;
}

.shell--collapsed .sidebar__user .sidebar__icon-btn {
  display: none;
}

.main {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  overflow: auto;
  padding: 22px 28px 40px;
  background: var(--bg);
}

@media (max-width: 900px) {
  .shell {
    flex-direction: column;
    height: auto;
    min-height: 100vh;
    overflow: visible;
  }

  .sidebar {
    flex: 0 0 auto;
    border-right: none;
    border-bottom: 1px solid var(--line);
  }

  .sidebar__brand {
    padding: 10px 12px 6px;
  }

  .sidebar__collapse,
  .sidebar__tag {
    display: none;
  }

  .sidebar__nav {
    flex-direction: row;
    overflow-x: auto;
    padding: 2px 8px 8px;
  }

  .sidebar__item {
    width: auto;
    flex: 0 0 auto;
    padding: 0 10px;
  }

  .sidebar__foot {
    flex-direction: row;
    align-items: center;
    flex-wrap: wrap;
    gap: 4px;
    padding: 4px 8px 8px;
    border-top: none;
  }

  .sidebar__about {
    width: auto;
  }

  .sidebar__user {
    margin: 0 0 0 auto;
    padding: 0;
  }

  .main {
    padding: 16px 14px 28px;
    overflow: visible;
  }
}
</style>
