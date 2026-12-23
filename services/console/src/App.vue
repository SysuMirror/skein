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
    primaryColor: "#4051d6",
    primaryColorHover: "#3343b7",
    primaryColorPressed: "#2b399f",
    primaryColorSuppl: "#4051d6",
    infoColor: "#4051d6",
    infoColorHover: "#3343b7",
    infoColorPressed: "#2b399f",
    infoColorSuppl: "#4051d6",
    successColor: "#137a4d",
    successColorHover: "#0f6a43",
    successColorPressed: "#0b5736",
    successColorSuppl: "#137a4d",
    warningColor: "#ad5a09",
    warningColorHover: "#934b06",
    warningColorPressed: "#793c04",
    warningColorSuppl: "#ad5a09",
    errorColor: "#c43a2f",
    errorColorHover: "#a83027",
    errorColorPressed: "#8d271f",
    errorColorSuppl: "#c43a2f",
    bodyColor: "#f5f3ee",
    cardColor: "#fffdf9",
    modalColor: "#fffdf9",
    popoverColor: "#fffdf9",
    borderColor: "rgba(41, 37, 36, 0.17)",
    dividerColor: "rgba(41, 37, 36, 0.09)",
    borderRadius: "10px",
    borderRadiusSmall: "8px",
    textColorBase: "#1c1917",
    textColor1: "#1c1917",
    textColor2: "#44403c",
    textColor3: "#736c65",
    placeholderColor: "#a59d94",
    fontFamily:
      '"Noto Sans SC", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif',
    fontFamilyMono: '"JetBrains Mono", "Cascadia Code", "SF Mono", ui-monospace, Consolas, monospace',
    fontSize: "14px",
    fontSizeSmall: "12px",
  },
  Button: { borderRadiusTiny: "7px", borderRadiusSmall: "10px", borderRadiusMedium: "10px", fontWeight: "550" },
  Dialog: { borderRadius: "18px" },
  Modal: { borderRadius: "18px" },
};

const darkOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: "#96a6ff",
    primaryColorHover: "#b4c0ff",
    primaryColorPressed: "#7e91ff",
    primaryColorSuppl: "#96a6ff",
    infoColor: "#96a6ff",
    infoColorHover: "#b4c0ff",
    infoColorPressed: "#7e91ff",
    infoColorSuppl: "#96a6ff",
    successColor: "#5fd394",
    successColorHover: "#7be0a7",
    successColorPressed: "#46bd7f",
    successColorSuppl: "#5fd394",
    warningColor: "#f2b756",
    warningColorHover: "#f6c77a",
    warningColorPressed: "#e0a43f",
    warningColorSuppl: "#f2b756",
    errorColor: "#fb8580",
    errorColorHover: "#fca5a1",
    errorColorPressed: "#f0706b",
    errorColorSuppl: "#fb8580",
    bodyColor: "#0b0d11",
    cardColor: "#14171d",
    modalColor: "#14171d",
    popoverColor: "#1b1f28",
    borderColor: "rgba(255, 255, 255, 0.17)",
    dividerColor: "rgba(255, 255, 255, 0.08)",
    borderRadius: "10px",
    borderRadiusSmall: "8px",
    textColorBase: "#f2f4fa",
    textColor1: "#f2f4fa",
    textColor2: "#d2d7e2",
    textColor3: "#969faf",
    placeholderColor: "#677082",
    fontFamily:
      '"Noto Sans SC", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif',
    fontFamilyMono: '"JetBrains Mono", "Cascadia Code", "SF Mono", ui-monospace, Consolas, monospace',
    fontSize: "14px",
    fontSizeSmall: "12px",
  },
  Button: { borderRadiusTiny: "7px", borderRadiusSmall: "10px", borderRadiusMedium: "10px", fontWeight: "550" },
  Dialog: { borderRadius: "18px" },
  Modal: { borderRadius: "18px" },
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
          <span class="brand-mark brand-mark--pulse" aria-hidden="true">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M3.5 15.5 8.2 10.6l4.8 5" />
              <path d="M10.6 9.2 15 5.2l5 4" />
              <path d="M5 19.5h14" />
            </svg>
          </span>
          <span class="boot__text">正在连接控制面…</span>
        </div>

        <div v-else-if="landing" class="landing">
          <div class="landing__mesh" aria-hidden="true"></div>
          <button type="button" class="icon-btn landing__theme" :title="isDark ? '切换到浅色' : '切换到深色'" @click="toggleTheme">
            <svg v-if="isDark" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round">
              <circle cx="8" cy="8" r="3.2" />
              <path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1" />
            </svg>
            <svg v-else width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
              <path d="M13.5 9.6A5.8 5.8 0 0 1 6.4 2.5a5.8 5.8 0 1 0 7.1 7.1z" />
            </svg>
          </button>
          <section class="landing__card">
            <div class="landing__brand">
              <span class="brand-mark brand-mark--xl" aria-hidden="true">
                <svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M3.5 15.5 8.2 10.6l4.8 5" />
                  <path d="M10.6 9.2 15 5.2l5 4" />
                  <path d="M5 19.5h14" />
                </svg>
              </span>
              <div>
                <p class="eyebrow">Skein · Super Agent 控制面</p>
                <h1 class="landing__name">雁阵</h1>
              </div>
            </div>
            <p class="landing__pitch">把一件事交给经理，方案、实施与验收都留下记录。</p>
            <p class="landing__copy">
              Router 在对话里接活，路由到项目会话，再让员工在隔离的 worktree、容器或端侧节点里干活；
              方案与提交都停在你的验收前，待办会主动推给你。
            </p>
            <div class="landing__status" :class="{ 'is-down': landingStatusDown }">
              <span class="landing__dot" aria-hidden="true"></span>
              <span>{{ landingStatus }}</span>
              <span v-if="store.authProvider" class="mono landing__provider">{{ store.authProvider }}</span>
            </div>
            <a v-if="store.authLoginUrl" class="btn btn--primary btn--lg landing__enter" :href="store.authLoginUrl">
              使用外部账号登录
              <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M3 8h9M8.5 4.5 12 8l-3.5 3.5" />
              </svg>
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
          <main class="main main--public">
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
              <span class="sidebar__brand-text">
                <span class="sidebar__name">雁阵</span>
                <span class="sidebar__tag">Skein</span>
              </span>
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

            <p class="sidebar__section">工作台</p>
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
                <span class="sidebar__icon" aria-hidden="true">
                  <svg v-if="item.icon === 'chat'" width="17" height="17" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M3 3.5h10a1.25 1.25 0 0 1 1.25 1.25v5.1A1.25 1.25 0 0 1 13 11.1H7.1L4.2 13.4V11.1H3A1.25 1.25 0 0 1 1.75 9.85v-5.1A1.25 1.25 0 0 1 3 3.5z" />
                  </svg>
                  <svg v-else-if="item.icon === 'works'" width="17" height="17" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                    <rect x="2.25" y="2.75" width="11.5" height="10.5" rx="2.25" />
                    <path d="M5.2 6.1h5.6M5.2 8.6h5.6M5.2 11.1h3.2" />
                  </svg>
                  <svg v-else-if="item.icon === 'memory'" width="17" height="17" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M8 2.2 9.4 5.9l3.8 1.4-3.8 1.4L8 12.4 6.6 8.7 2.8 7.3l3.8-1.4L8 2.2z" />
                    <path d="M12.6 10.8l.6 1.5 1.5.6-1.5.6-.6 1.5-.6-1.5-1.5-.6 1.5-.6.6-1.5z" />
                  </svg>
                  <svg v-else width="17" height="17" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M1.75 8h2.4l1.6-4.4 2.9 8.8 1.7-4.4h3.9" />
                  </svg>
                </span>
                <span class="sidebar__label">{{ item.label }}</span>
              </button>
            </nav>

            <div class="sidebar__foot">
              <button type="button" class="sidebar__item sidebar__about" :class="{ active: route.path === '/about' }" title="这是什么" @click="openNav('/about')">
                <span class="sidebar__icon" aria-hidden="true">
                  <svg width="17" height="17" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                    <circle cx="8" cy="8" r="5.75" />
                    <path d="M8 7.2v3.6M8 5.1v.1" />
                  </svg>
                </span>
                <span class="sidebar__label">这是什么</span>
              </button>
              <button type="button" class="sidebar__item" :title="isDark ? '切换到浅色' : '切换到深色'" @click="toggleTheme">
                <span class="sidebar__icon" aria-hidden="true">
                  <svg v-if="isDark" width="17" height="17" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round">
                    <circle cx="8" cy="8" r="3.2" />
                    <path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1" />
                  </svg>
                  <svg v-else width="17" height="17" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M13.5 9.6A5.8 5.8 0 0 1 6.4 2.5a5.8 5.8 0 1 0 7.1 7.1z" />
                  </svg>
                </span>
                <span class="sidebar__label">{{ isDark ? "浅色外观" : "深色外观" }}</span>
              </button>
              <div v-if="store.user" class="sidebar__user" :title="store.user.name || store.user.email">
                <span class="sidebar__avatar" aria-hidden="true">{{ userInitial }}</span>
                <span class="sidebar__user-meta">
                  <span class="sidebar__user-name">{{ store.user.name || store.user.email }}</span>
                  <span v-if="store.roleLabel" class="sidebar__role">{{ store.roleLabel }}</span>
                </span>
                <button type="button" class="sidebar__icon-btn" title="退出" @click="applyLogout">
                  <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <path d="M6.25 2.75H4a1.25 1.25 0 0 0-1.25 1.25v8A1.25 1.25 0 0 0 4 13.25h2.25M10.25 5.5 12.75 8l-2.5 2.5M12.5 8H6" />
                  </svg>
                </button>
              </div>
            </div>
          </aside>
          <main class="main">
            <div class="main__bg" aria-hidden="true"></div>
            <div class="main__inner">
              <ErrorBar v-if="degraded" message="鉴权服务暂时不可用，已保留上次身份" @retry="store.refresh()" />
              <ErrorBar v-if="store.error" :message="store.error" @retry="store.refresh()" />
              <router-view />
            </div>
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

.brand-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  flex: 0 0 auto;
  border-radius: 10px;
  background: linear-gradient(140deg, #5668f0, #8b6df0 58%, #cf6b45);
  color: #fff;
  box-shadow: 0 6px 16px -8px rgba(86, 104, 240, 0.8);
}

.brand-mark--xl {
  width: 54px;
  height: 54px;
  border-radius: 17px;
}

.brand-mark--pulse {
  animation: mark-breathe 1.8s ease-in-out infinite;
}

@keyframes mark-breathe {
  0%, 100% { transform: scale(1); opacity: 0.85; }
  50% { transform: scale(1.06); opacity: 1; }
}

/* ---------- Boot ---------- */

.boot {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 14px;
  height: 100vh;
  background: var(--glow), var(--bg);
  color: var(--muted);
  font-size: 13px;
}

/* ---------- Landing ---------- */

.landing {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: 28px;
  overflow: hidden;
  background: var(--glow), var(--bg);
}

.landing__mesh {
  position: absolute;
  inset: -20%;
  background:
    radial-gradient(38% 32% at 22% 28%, color-mix(in srgb, var(--accent) 16%, transparent), transparent 70%),
    radial-gradient(34% 30% at 78% 24%, color-mix(in srgb, var(--violet) 14%, transparent), transparent 70%),
    radial-gradient(36% 34% at 66% 78%, color-mix(in srgb, var(--accent-2) 10%, transparent), transparent 70%);
  filter: blur(10px);
  pointer-events: none;
}

.landing__theme {
  position: absolute;
  top: 22px;
  right: 24px;
  z-index: 2;
}

.landing__card {
  position: relative;
  width: 100%;
  max-width: 468px;
  padding: 34px 36px 24px;
  border: 1px solid color-mix(in srgb, var(--line) 85%, transparent);
  border-radius: 26px;
  background: color-mix(in srgb, var(--bg-elevated) 88%, transparent);
  backdrop-filter: blur(18px);
  box-shadow: var(--shadow-2);
}

.landing__brand {
  display: flex;
  align-items: center;
  gap: 15px;
}

.landing__name {
  margin: 0;
  color: var(--text);
  font-size: 25px;
  font-weight: 750;
  letter-spacing: 0.04em;
}

.landing__brand .eyebrow {
  margin-bottom: 2px;
}

.landing__pitch {
  margin: 24px 0 0;
  color: var(--text);
  font-size: 18px;
  font-weight: 680;
  line-height: 1.5;
  letter-spacing: -0.015em;
}

.landing__copy {
  margin: 10px 0 0;
  color: var(--muted);
  font-size: 13.5px;
  line-height: 1.75;
}

.landing__status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin-top: 20px;
  padding: 5px 12px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 12px;
}

.landing__provider {
  color: var(--text);
  font-size: 11px;
}

.landing__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ok);
  box-shadow: 0 0 0 3px var(--ok-soft);
}

.landing__status.is-down .landing__dot {
  background: var(--bad);
  box-shadow: 0 0 0 3px var(--bad-soft);
}

.landing__enter {
  display: flex;
  width: 100%;
  margin-top: 18px;
}

.landing__enter:hover {
  text-decoration: none;
}

.landing__hint {
  margin: 18px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.65;
}

.landing__error {
  margin: 12px 0 0;
  padding: 9px 12px;
  border-radius: var(--radius-sm);
  background: var(--bad-soft);
  color: var(--bad);
  font-size: 12.5px;
}

.landing__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 26px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
  color: var(--faint);
  font-size: 12px;
}

.landing__about {
  color: var(--muted);
  font-weight: 550;
}

/* ---------- Shell ---------- */

.shell {
  display: flex;
  height: 100vh;
  overflow: hidden;
  background: var(--bg);
}

.public-page {
  height: 100vh;
  overflow: auto;
  background: var(--glow), var(--bg);
}

.sidebar {
  position: relative;
  z-index: 3;
  flex: 0 0 246px;
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 14px 12px 12px;
  border-right: 1px solid var(--line);
  background: var(--bg-elevated);
  transition: flex-basis 0.18s ease, padding 0.18s ease;
}

.sidebar__brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 6px 14px;
}

.sidebar__brand-text {
  display: flex;
  align-items: baseline;
  gap: 7px;
  min-width: 0;
}

.sidebar__name {
  color: var(--text);
  font-size: 17px;
  font-weight: 750;
  letter-spacing: 0.04em;
}

.sidebar__tag {
  padding: 1px 7px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font: 600 10px/1.6 var(--mono);
  letter-spacing: 0.04em;
}

.sidebar__icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: none;
  border-radius: 9px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.sidebar__icon-btn:hover {
  background: var(--bg-sunken);
  color: var(--text);
}

.sidebar__collapse {
  margin-left: auto;
}

.sidebar__section {
  margin: 4px 10px 7px;
  color: var(--faint);
  font: 650 10.5px/1.4 var(--mono);
  letter-spacing: 0.1em;
  text-transform: uppercase;
}

.sidebar__nav {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 0;
  min-height: 0;
  overflow: auto;
}

.sidebar__item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 11px;
  width: 100%;
  height: 40px;
  padding: 0 11px;
  border: none;
  border-radius: 11px;
  background: transparent;
  color: var(--muted);
  font: 550 13.5px/1.4 var(--sans);
  text-align: left;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.sidebar__item:hover {
  background: var(--bg-hover);
  color: var(--text);
}

.sidebar__item.active {
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 650;
}

.sidebar__item.active::before {
  content: "";
  position: absolute;
  left: 0;
  top: 11px;
  bottom: 11px;
  width: 3px;
  border-radius: 3px;
  background: var(--accent);
}

.sidebar__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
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
  padding: 9px 0 0;
  border-top: 1px solid var(--line);
}

.sidebar__user {
  display: flex;
  align-items: center;
  gap: 9px;
  margin-top: 6px;
  padding: 9px 8px 4px;
  border-radius: 12px;
  background: var(--bg-hover);
}

.sidebar__avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex: 0 0 auto;
  border-radius: 10px;
  background: linear-gradient(135deg, var(--accent), var(--violet));
  color: var(--accent-contrast);
  font-size: 12.5px;
  font-weight: 700;
}

[data-theme="dark"] .sidebar__avatar {
  color: #0c101f;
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
  font-weight: 600;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sidebar__role {
  color: var(--faint);
  font-size: 11px;
}

.shell--collapsed .sidebar {
  flex-basis: 68px;
  padding: 14px 10px 12px;
}

.shell--collapsed .sidebar__brand {
  justify-content: center;
  padding: 4px 0 14px;
}

.shell--collapsed .sidebar__brand-text,
.shell--collapsed .sidebar__section,
.shell--collapsed .sidebar__label,
.shell--collapsed .sidebar__user-meta,
.shell--collapsed .sidebar__collapse {
  display: none;
}

.shell--collapsed .sidebar__item {
  justify-content: center;
  padding: 0;
}

.shell--collapsed .sidebar__item.active::before {
  display: none;
}

.shell--collapsed .sidebar__user {
  justify-content: center;
  padding: 6px 0 4px;
  background: transparent;
}

.shell--collapsed .sidebar__user .sidebar__icon-btn {
  display: none;
}

.main {
  position: relative;
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  overflow: auto;
  background: var(--bg);
}

.main__bg {
  position: fixed;
  inset: 0 0 auto 246px;
  height: 320px;
  background: var(--glow);
  pointer-events: none;
  transition: left 0.18s ease;
}

.shell--collapsed .main__bg {
  left: 68px;
}

.main__inner {
  position: relative;
  z-index: 1;
  padding: 20px 26px 30px;
}

.main.main--public {
  padding: 0;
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
    padding: 10px 12px 8px;
    border-right: none;
    border-bottom: 1px solid var(--line);
  }

  .sidebar__brand {
    padding: 0 2px 8px;
  }

  .sidebar__section,
  .sidebar__collapse,
  .sidebar__tag,
  .sidebar__about {
    display: none;
  }

  .sidebar__nav {
    flex-direction: row;
    gap: 6px;
    overflow-x: auto;
  }

  .sidebar__item {
    width: auto;
    height: 36px;
    gap: 6px;
    padding: 0 12px;
  }

  .sidebar__item.active::before {
    display: none;
  }

  .sidebar__label {
    display: inline;
  }

  .sidebar__foot {
    flex-direction: row;
    align-items: center;
    gap: 4px;
    padding: 8px 0 0;
    border-top: none;
  }

  .sidebar__user {
    margin: 0 0 0 auto;
    padding: 0;
    background: transparent;
  }

  .main {
    overflow: visible;
  }

  .main__bg {
    display: none;
  }

  .main__inner {
    padding: 16px 14px 28px;
  }
}
</style>
