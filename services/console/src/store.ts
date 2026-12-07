import { defineStore } from "pinia";
import {
  ApiError,
  fetchSummary,
  logoutRequest,
  probeSession,
  type SessionInfo,
  type SessionUser,
} from "./api";

let rerun = false;

export const useConsoleStore = defineStore("console", {
  state: () => ({
    connected: false,
    unauthorized: true,
    booted: false,
    lastRefreshAt: null as number | null,
    error: null as string | null,
    refreshing: false,
    authProvider: "",
    authLoginUrl: "",
    authLogoutUrl: "",
    user: null as SessionUser | null,
    permissions: [] as string[],
    features: { pr_review: false },
    authDown: false,
  }),
  getters: {
    /** Whether the current account may do something; the server checks again. */
    can(): (permission: string) => boolean {
      return (permission: string) => this.permissions.includes(permission);
    },
    roleLabel(): string {
      switch (this.user?.role) {
        case "owner":
          return "负责人";
        case "admin":
          return "管理员";
        case "member":
          return "成员";
        default:
          return "";
      }
    },
  },
  actions: {
    clearConnection() {
      this.connected = false;
      this.unauthorized = true;
      this.user = null;
      this.permissions = [];
      this.features = { pr_review: false };
      this.error = null;
    },
    async refresh() {
      if (this.refreshing) {
        rerun = true;
        return;
      }
      this.refreshing = true;
      try {
        do {
          rerun = false;
          await this.probe();
        } while (rerun);
      } finally {
        this.refreshing = false;
        this.booted = true;
      }
    },
    apply(session: SessionInfo) {
      this.authProvider = session.provider ?? "";
      this.authLoginUrl = session.login_url ?? "";
      this.authLogoutUrl = session.logout_url ?? "";
      this.user = session.user ?? null;
      this.permissions = session.permissions ?? [];
      this.features = {
        pr_review: session.features?.pr_review === true,
      };
      this.connected = this.user != null;
      this.unauthorized = this.user == null;
      this.authDown = false;
      this.lastRefreshAt = Date.now();
    },
    async probe() {
      this.error = null;
      try {
        const session = await probeSession();
        this.apply(session);
      } catch (err) {
        if (err instanceof ApiError && err.status === 503) {
          // The external auth service is unreachable: keep the identity we already had.
          this.authDown = true;
          this.error = null;
          if (this.user == null) {
            this.connected = false;
            this.unauthorized = true;
          }
          return;
        }
        this.connected = false;
        if (err instanceof ApiError && err.status === 401) {
          this.unauthorized = true;
          this.user = null;
          this.permissions = [];
          this.error = null;
          return;
        }
        this.error = err instanceof Error && err.message ? err.message : "网络错误";
      }
    },
    async logout() {
      try {
        const result = await logoutRequest();
        this.clearConnection();
        if (result.logout_url) {
          window.location.assign(result.logout_url);
          return;
        }
      } catch {
        this.clearConnection();
      }
    },
    async ensureFresh() {
      if (!this.connected) return;
      try {
        await fetchSummary();
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) this.clearConnection();
      }
    },
  },
});
