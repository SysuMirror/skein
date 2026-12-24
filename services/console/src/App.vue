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
import Icon from "./components/Icon.vue";
import { usePhone } from "./phone";
import MobileSheet from "./components/MobileSheet.vue";
import ErrorBar from "./components/ErrorBar.vue";
import { useConsoleStore } from "./store";

const phone = usePhone();
const account = ref(false);
const mainPanel = ref<HTMLElement | null>(null);
const store = useConsoleStore();
const route = useRoute();
const router = useRouter();
const portalPath = document.querySelector<HTMLMetaElement>('meta[name="skein-review-portal"]')?.content;
const portal = computed(() => {
  if (store.projects.length && store.can("work.review")) return "#/works?status=review";
  if (!store.can("work.review") || !portalPath || !/^\/[\w/-]+$/.test(portalPath)) return "";
  const target = new URL(portalPath, location.origin);
  return target.origin === location.origin ? target.pathname : "";
});
function enterPortal() {
  if (portal.value) location.assign(portal.value);
}

const lightOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: "#b8421b",
    primaryColorHover: "#983312",
    primaryColorPressed: "#802a11",
    primaryColorSuppl: "#b8421b",
    infoColor: "#b8421b",
    infoColorHover: "#983312",
    infoColorPressed: "#802a11",
    infoColorSuppl: "#b8421b",
    successColor: "#277558",
    successColorHover: "#0f6a43",
    successColorPressed: "#0b5736",
    successColorSuppl: "#277558",
    warningColor: "#996015",
    warningColorHover: "#934b06",
    warningColorPressed: "#793c04",
    warningColorSuppl: "#996015",
    errorColor: "#be3a39",
    errorColorHover: "#a83027",
    errorColorPressed: "#8d271f",
    errorColorSuppl: "#be3a39",
    bodyColor: "#f8f7f4",
    cardColor: "#ffffff",
    modalColor: "#ffffff",
    popoverColor: "#ffffff",
    borderColor: "rgba(52, 41, 30, 0.17)",
    dividerColor: "rgba(52, 41, 30, 0.09)",
    borderRadius: "10px",
    borderRadiusSmall: "8px",
    textColorBase: "#232220",
    textColor1: "#232220",
    textColor2: "#484644",
    textColor3: "#706c66",
    placeholderColor: "#817d76",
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
    primaryColor: "#ff946d",
    primaryColorHover: "#ffb399",
    primaryColorPressed: "#fc8255",
    primaryColorSuppl: "#ff946d",
    infoColor: "#ff946d",
    infoColorHover: "#ffb399",
    infoColorPressed: "#fc8255",
    infoColorSuppl: "#ff946d",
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
    bodyColor: "#191918",
    cardColor: "#212120",
    modalColor: "#212120",
    popoverColor: "#30302d",
    borderColor: "rgba(255, 255, 255, 0.17)",
    dividerColor: "rgba(255, 255, 255, 0.08)",
    borderRadius: "10px",
    borderRadiusSmall: "8px",
    textColorBase: "#f6f4ef",
    textColor1: "#f6f4ef",
    textColor2: "#dedbd4",
    textColor3: "#b6b2ab",
    placeholderColor: "#a39e97",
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
  { label: "任务", key: "/works", icon: "works" },
  { label: "项目", key: "/projects", icon: "folder" },
  { label: "记忆", key: "/memories", icon: "memory" },
  { label: "动态", key: "/activity", icon: "activity" },
] as const;

const isDark = ref(document.documentElement.dataset.theme === "dark");
watch(isDark, (value) => {
  document.documentElement.dataset.theme = value ? "dark" : "light";
  localStorage.setItem("skein.theme", value ? "dark" : "light");
});

function toggleTheme() {
  isDark.value = !isDark.value;
}

function navActive(key: string) {
  return route.path === key || route.path.startsWith(`${key}/`);
}

watch(() => route.path, () => {
  account.value = false;
  if (phone.value) mainPanel.value?.scrollTo(0, 0);
});

function openNav(key: string) {
  account.value = false;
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
  store.authDown ? "身份服务不可用" : store.error ? "连接异常" : "服务在线",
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
            <Icon name="flock" :size="28" />
          </span>
          <span class="boot__text">正在连接雁阵…</span>
        </div>

        <div v-else-if="landing" class="landing">
          <button type="button" class="icon-btn landing__theme" :title="isDark ? '切换到浅色' : '切换到深色'" @click="toggleTheme">
            <Icon :name="isDark ? 'sun' : 'moon'" />
          </button>
          <section class="landing__card">
            <div class="landing__brand">
              <span class="brand-mark brand-mark--xl" aria-hidden="true">
                <Icon name="flock" :size="28" />
              </span>
              <div>
                <h1 class="landing__name">雁阵</h1>
              </div>
            </div>
            <p class="landing__pitch">从一段对话到一次验收</p>
            <p class="landing__copy">在对话中安排任务，跟踪每次执行，查看方案和代码改动。</p>
            <div class="landing__status" :class="{ 'is-down': landingStatusDown }">
              <span class="landing__dot" aria-hidden="true"></span>
              <span>{{ landingStatus }}</span>
              <span v-if="store.authProvider" class="mono landing__provider">{{ store.authProvider }}</span>
            </div>
            <a v-if="store.authLoginUrl" class="btn btn--primary btn--lg landing__enter" :href="store.authLoginUrl">
              使用外部账号登录
              <Icon name="next" :size="17" />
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

        <div v-else class="shell">
          <aside class="rail" aria-label="主导航">
            <router-link class="home" to="/chat" title="雁阵"><Icon name="flock" :size="32" />雁阵</router-link>
            <nav>
              <button v-for="item in NAV.filter(n => (n.key !== '/projects' || store.hub) && (!phone || !store.hub || n.key !== '/activity'))" :key="item.key" :aria-current="navActive(item.key) ? 'page' : undefined"
                @click="openNav(item.key)">
                <Icon :name="item.icon" :size="24" :weight="navActive(item.key) ? 'fill' : 'duotone'" />{{ item.label }}
              </button>
              <button v-if="portal" @click="enterPortal">
                <Icon name="check" :size="24" weight="duotone" />验收
              </button>
              <button v-if="phone" @click="account = true">
                <Icon name="account" :size="24" weight="duotone" />我的
              </button>
            </nav>
            <MobileSheet v-if="phone && account" title="我的" @close="account = false">
              <div class="sheet-actions">
                <strong><Icon name="flock" :size="28" />{{ store.user?.name || store.user?.email }}</strong>
                <button @click="toggleTheme"><Icon :name="isDark ? 'sun' : 'moon'" />{{ isDark ? '浅色外观' : '深色外观' }}</button>
                <button v-if="store.hub" @click="openNav('/activity')"><Icon name="activity" />动态</button>
                <button @click="openNav('/about')"><Icon name="info" />使用说明</button>
                <button @click="applyLogout"><Icon name="logout" />退出登录</button>
              </div>
            </MobileSheet>
            <div v-if="!phone" class="tools">
              <button title="使用说明" @click="openNav('/about')"><Icon name="info" /></button>
              <button :title="isDark ? '浅色外观' : '深色外观'" @click="toggleTheme">
                <Icon :name="isDark ? 'sun' : 'moon'" />
              </button>
              <span v-if="store.user" class="avatar" :title="store.user.name || store.user.email">{{ userInitial }}</span>
              <button title="退出" @click="applyLogout"><Icon name="logout" /></button>
            </div>
          </aside>
          <main ref="mainPanel" class="main">
            <div class="main__inner" :class="{ workspace: navActive('/chat') }">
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
  background: var(--accent-soft);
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
  background: var(--bg);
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
  background: var(--bg);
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
  border-radius: 14px;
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
  display: grid;
  grid-template-columns: 76px minmax(0, 1fr);
  height: 100dvh;
}
.rail, .rail nav, .tools, .home, .rail button {
  display: flex;
  flex-direction: column;
  align-items: center;
}
.rail {
  background: var(--bg-elevated);
  color: var(--muted);
  border-right: 1px solid var(--line);
  overflow: auto;
  padding: 15px 0 16px;
  gap: 28px;
}
.home { color: var(--text); font-size: 14px; font-weight: 700; letter-spacing: 1px; gap: 3px; }
.rail nav { gap: 9px; }
.rail button {
  border: none;
  background: none;
  color: inherit;
  justify-content: center;
  gap: 4px;
  border-radius: 10px;
  width: 54px;
  height: 56px;
  font-size: 12px;
  cursor: pointer;
}
.rail button:hover { color: var(--text); background: var(--bg-hover); }
.rail button[aria-current] { color: var(--accent); background: var(--accent-soft); font-weight: 650; }
.rail button[aria-current] svg { color: var(--brand); }
.tools { margin-top: auto; gap: 5px; }
.tools button { width: 36px; height: 36px; }
.avatar { border-radius: 50%; padding: 5px; width: 32px; text-align: center; background: var(--bg-sunken); color: var(--text); font-weight: 600; }
.main { overflow: auto; min-width: 0; }
.main__inner, .main--public { padding: clamp(16px, 2.2vw, 36px); }
.workspace { display: flex; flex-direction: column; height: 100%; padding: 0; }
@media (max-width: 800px) {
  .shell { grid-template-columns: 1fr; grid-template-rows: minmax(0, 1fr) auto; }
  .shell { padding-top: env(safe-area-inset-top); }
  .main { grid-row: 1; overscroll-behavior-y: contain; }
  .main__inner:not(.workspace) { padding: 0 12px 16px; }
  .rail { grid-row: 2; padding: 0 0 env(safe-area-inset-bottom); border: 0; border-top: 1px solid var(--line); }
  .home { display: none; }
  .rail nav { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; width: 100%; gap: 0; }
  .rail button { width: 100%; height: 58px; gap: 2px; font-size: 11px; }
  .rail button[aria-current] { background: transparent; }
}
</style>
