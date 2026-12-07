<script setup lang="ts">
import { computed, onMounted, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  darkTheme,
  dateZhCN,
  zhCN,
  NButton,
  NConfigProvider,
  NDialogProvider,
  NMessageProvider,
  type GlobalThemeOverrides,
} from "naive-ui";
import ErrorBar from "./components/ErrorBar.vue";
import SkyCanvas from "./components/SkyCanvas.vue";
import { useLiveStore } from "./live";
import { useConsoleStore } from "./store";

const store = useConsoleStore();
const live = useLiveStore();
const route = useRoute();
const router = useRouter();

const themeOverrides: GlobalThemeOverrides = {
  common: {
    primaryColor: "#4fd8eb",
    primaryColorHover: "#7ae6f4",
    primaryColorPressed: "#2fb8cc",
    primaryColorSuppl: "#4fd8eb",
    infoColor: "#6ea8fe",
    infoColorHover: "#8ebbff",
    infoColorPressed: "#4d8eeb",
    infoColorSuppl: "#6ea8fe",
    successColor: "#57d9a3",
    successColorHover: "#7ee4b8",
    successColorPressed: "#36c48a",
    successColorSuppl: "#57d9a3",
    warningColor: "#f5b942",
    warningColorHover: "#ffcb6b",
    warningColorPressed: "#e0a428",
    warningColorSuppl: "#f5b942",
    errorColor: "#f26d7d",
    errorColorHover: "#ff8b98",
    errorColorPressed: "#e05264",
    errorColorSuppl: "#f26d7d",
    bodyColor: "#04060e",
    cardColor: "#0a1024",
    modalColor: "#0a1024",
    popoverColor: "#10182e",
    tableColor: "#0a1024",
    tableHeaderColor: "#10182e",
    tableColorHover: "rgba(79, 216, 235, 0.06)",
    tableColorStriped: "#0c1428",
    inputColor: "transparent",
    hoverColor: "rgba(79, 216, 235, 0.08)",
    pressedColor: "rgba(79, 216, 235, 0.14)",
    borderColor: "#303a54",
    dividerColor: "#303a54",
    borderRadius: "0",
    borderRadiusSmall: "0",
    textColorBase: "#dfe6ff",
    textColor1: "#dfe6ff",
    textColor2: "#c5d0ee",
    textColor3: "#7d89b8",
    placeholderColor: "#7d89b8",
    iconColor: "#7d89b8",
    iconColorHover: "#4fd8eb",
    scrollbarColor: "rgba(79, 216, 235, 0.35)",
    scrollbarColorHover: "rgba(79, 216, 235, 0.55)",
    fontFamily: '"Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
    fontFamilyMono: '"Cascadia Mono", "Sarasa Mono SC", ui-monospace, monospace',
    fontSize: "13px",
    fontSizeSmall: "12px",
  },
  Menu: {
    color: "transparent",
    itemColorHover: "transparent",
    itemColorActive: "transparent",
    itemColorActiveHover: "transparent",
    itemColorActiveCollapsed: "transparent",
    itemTextColor: "#7d89b8",
    itemTextColorHover: "#4fd8eb",
    itemTextColorActive: "#4fd8eb",
    itemTextColorActiveHover: "#4fd8eb",
    itemTextColorHorizontal: "#7d89b8",
    itemTextColorHoverHorizontal: "#4fd8eb",
    itemTextColorActiveHorizontal: "#4fd8eb",
    itemTextColorActiveHoverHorizontal: "#4fd8eb",
    itemIconColor: "#7d89b8",
    itemIconColorHover: "#4fd8eb",
    itemIconColorActive: "#4fd8eb",
    itemIconColorActiveHover: "#4fd8eb",
    arrowColor: "#7d89b8",
    arrowColorHover: "#4fd8eb",
    arrowColorActive: "#4fd8eb",
    arrowColorActiveHover: "#4fd8eb",
    borderRadius: "0px",
  },
  Input: {
    color: "transparent",
    colorHover: "transparent",
    colorFocus: "transparent",
    textColor: "#dfe6ff",
    placeholderColor: "#7d89b8",
    caretColor: "#4fd8eb",
    iconColor: "#7d89b8",
    iconColorHover: "#4fd8eb",
    border: "1px solid transparent",
    borderHover: "1px solid transparent",
    borderFocus: "1px solid transparent",
    boxShadowFocus: "none",
    borderRadius: "0",
  },
  Button: {
    color: "transparent",
    colorHover: "rgba(79, 216, 235, 0.08)",
    colorPressed: "rgba(79, 216, 235, 0.14)",
    colorFocus: "transparent",
    colorQuaternary: "transparent",
    colorQuaternaryHover: "transparent",
    colorQuaternaryPressed: "transparent",
    textColor: "#dfe6ff",
    textColorHover: "#4fd8eb",
    textColorPressed: "#2fb8cc",
    textColorFocus: "#dfe6ff",
    border: "1px solid #303a54",
    borderHover: "1px solid #4fd8eb",
    borderPressed: "1px solid #2fb8cc",
    borderFocus: "1px solid #4fd8eb",
    rippleColor: "transparent",
    colorPrimary: "#4fd8eb",
    colorHoverPrimary: "#7ae6f4",
    colorPressedPrimary: "#2fb8cc",
    colorFocusPrimary: "#4fd8eb",
    textColorPrimary: "#041018",
    textColorHoverPrimary: "#041018",
    textColorPressedPrimary: "#041018",
    textColorFocusPrimary: "#041018",
    borderPrimary: "1px solid #4fd8eb",
    borderHoverPrimary: "1px solid #7ae6f4",
    borderPressedPrimary: "1px solid #2fb8cc",
    borderFocusPrimary: "1px solid #4fd8eb",
    rippleColorPrimary: "transparent",
  },
};

// 导航只显示当前账号用得上的入口；服务端仍会再判一次权限
const navItems = computed(() =>
  [
    { label: "今日", key: "/inbox", show: true },
    { label: "Agent", key: "/agent", show: store.can("router.chat") },
    { label: "工单", key: "/tickets", show: true },
    { label: "外部 PR", key: "/external-prs", show: store.features.pr_review },
    { label: "运行", key: "/fleet", show: true },
  ].filter((item) => item.show),
);

const RUNS_NAV = computed(() =>
  [
    { label: "总览", key: "/fleet", show: true },
    { label: "节点", key: "/nodes", show: true },
    { label: "Worker", key: "/workers", show: true },
    { label: "事件", key: "/events", show: true },
    { label: "会话", key: "/calls", show: true },
    { label: "信号", key: "/signals", show: true },
    { label: "连接器", key: "/connectors", show: store.can("connector.manage") },
  ].filter((item) => item.show),
);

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

async function refreshAll() {
  await store.refresh();
  if (store.connected) {
    await live.refreshNow();
  }
}

const latestRefreshAt = computed(() => {
  const sessionAt = store.lastRefreshAt ?? 0;
  const liveAt = live.updatedAt || 0;
  const latest = Math.max(sessionAt, liveAt);
  return latest > 0 ? latest : null;
});

const refreshLabel = computed(() =>
  latestRefreshAt.value == null ? "尚未刷新" : formatStamp(latestRefreshAt.value),
);

const refreshIso = computed(() =>
  latestRefreshAt.value == null ? undefined : new Date(latestRefreshAt.value).toISOString(),
);

function formatStamp(ts: number): string {
  const date = new Date(ts);
  const pad = (value: number) => String(value).padStart(2, "0");
  const month = pad(date.getMonth() + 1);
  const day = pad(date.getDate());
  const hours = pad(date.getHours());
  const minutes = pad(date.getMinutes());
  const seconds = pad(date.getSeconds());
  return `${date.getFullYear()}-${month}-${day} ${hours}:${minutes}:${seconds}`;
}

const section = computed<"runs" | null>(() => {
  const roots = ["/fleet", "/nodes", "/workers", "/events", "/calls", "/signals", "/connectors"];
  if (roots.some((root) => route.path === root || route.path.startsWith(`${root}/`))) {
    return "runs";
  }
  return null;
});

const subItems = computed(() => (section.value === "runs" ? RUNS_NAV.value : []));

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
  void store.refresh();
});
</script>

<template>
  <n-config-provider
    class="app-root"
    :theme="darkTheme"
    :theme-overrides="themeOverrides"
    :locale="zhCN"
    :date-locale="dateZhCN"
  >
    <n-message-provider>
      <n-dialog-provider>
        <div class="hud-corner hud-tl" aria-hidden="true"></div>
        <div class="hud-corner hud-tr" aria-hidden="true"></div>
        <div class="hud-corner hud-bl" aria-hidden="true"></div>
        <div class="hud-corner hud-br" aria-hidden="true"></div>

        <div v-if="booting" class="boot" role="status" aria-live="polite">
          <span class="boot__dot" aria-hidden="true"></span>
          <span>正在连接控制面…</span>
        </div>

        <div v-else-if="landing" class="landing">
          <sky-canvas :landing="true" />
          <div class="landing__frame">
            <header class="landing__top">
              <div class="landing__brand">
                <span class="landing__mark">雁阵</span>
                <span class="landing__brandline">SKEIN // AGENT GRID</span>
              </div>
              <div class="landing__status" :class="{ 'is-down': landingStatusDown }">
                <span class="landing__dot" aria-hidden="true"></span>
                <span>{{ landingStatus }}</span>
                <span v-if="store.authProvider" class="landing__provider mono">
                  {{ store.authProvider }}
                </span>
              </div>
            </header>

            <div class="landing__deck">
              <section class="landing__intro">
                <p class="landing__kicker">控制面入口</p>
                <h1><span>雁</span><span>阵</span></h1>
                <p class="landing__pitch">把真实用户反馈，变成可验收的修复。</p>
                <p class="landing__copy">
                  登录、身份与角色由部署方的系统负责。Skein 只接收一个已认证的人，
                  把工单派给隔离的 Worker，并在人的验收前停下。
                </p>
                <dl class="landing__facts">
                  <div><dt>身份</dt><dd>SSO、网关或插件</dd></div>
                  <div><dt>权限</dt><dd>成员 / 管理员 / 负责人</dd></div>
                  <div><dt>密码</dt><dd>不经过 Skein</dd></div>
                </dl>
              </section>

              <section class="landing__gate" aria-labelledby="landing-gate-title">
                <p class="landing__gate-label">身份入口</p>
                <h2 id="landing-gate-title">进入调度台</h2>
                <p class="landing__gate-copy">使用部署方的账号完成登录，然后回到这里。</p>
                <a v-if="store.authLoginUrl" class="landing__enter" :href="store.authLoginUrl">
                  <span>使用外部账号登录</span>
                  <span class="landing__enter-arrow" aria-hidden="true">→</span>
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
                <div class="landing__gate-foot">
                  <router-link to="/about" class="landing__about">这是什么？</router-link>
                  <span class="landing__trust">
                    <span class="landing__trust-dot" aria-hidden="true"></span>
                    身份由外部系统签发
                  </span>
                </div>
              </section>
            </div>

            <footer class="landing__foot">
              <span class="mono">SKEIN / CONTROL PLANE</span>
              <span>人的验收是最后一道闸</span>
            </footer>
          </div>
        </div>

        <div v-else-if="publicAbout" class="public-page">
          <main class="main">
            <router-view />
          </main>
        </div>

        <div v-else class="shell">
          <header class="topbar">
            <div class="brand">
              <h1>雁阵</h1>
              <span class="brand__sub">SKEIN // AGENT GRID</span>
            </div>
            <nav class="nav" aria-label="主导航">
              <button
                v-for="item in navItems"
                :key="item.key"
                type="button"
                class="nav__item"
                :class="{ active: navActive(item.key) }"
                :aria-current="navActive(item.key) ? 'page' : undefined"
                @click="openNav(item.key)"
              >
                {{ item.label }}
              </button>
            </nav>
            <div class="topbar__meta">
              <div class="conn" :class="{ live: store.connected, push: live.state === 'open' }">
                <span class="conn__dot" aria-hidden="true"></span>
                <span>{{ feedLabel }}</span>
              </div>
              <div class="topbar__clock">
                <span>最近刷新</span>
                <time :key="latestRefreshAt ?? 0" class="mono" :datetime="refreshIso">{{ refreshLabel }}</time>
              </div>
              <n-button
                class="topbar__refresh"
                quaternary
                size="small"
                :loading="store.refreshing || live.refreshing"
                @click="refreshAll"
              >
                刷新
              </n-button>
              <div v-if="store.user" class="whoami">
                <span class="whoami__name">{{ store.user.name || store.user.email }}</span>
                <span
                  v-if="store.roleLabel && store.roleLabel !== (store.user.name || store.user.email)"
                  class="whoami__role"
                >{{ store.roleLabel }}</span>
                <button type="button" class="whoami__out" @click="applyLogout">退出</button>
              </div>
            </div>
          </header>
          <nav v-if="subItems.length" class="subnav" aria-label="二级导航">
            <button
              v-for="item in subItems"
              :key="item.key"
              type="button"
              class="subnav__item"
              :class="{ active: subnavActive(item.key) }"
              :aria-current="subnavActive(item.key) ? 'page' : undefined"
              @click="openNav(item.key)"
            >
              {{ item.label }}
            </button>
          </nav>
          <main class="main">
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
