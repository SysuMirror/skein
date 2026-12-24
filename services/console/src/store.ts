import { defineStore } from "pinia";
import {
  ApiError,
  errorText,
  logoutRequest,
  probeSession,
  type SessionInfo,
  type ProjectInfo,
  type SessionUser,
} from "./api";

let rerun = false;

export const useConsoleStore = defineStore("console", {
  state: () => ({
    connected: false,
    booted: false,
    error: null as string | null,
    refreshing: false,
    authProvider: "",
    authLoginUrl: "",
    user: null as SessionUser | null,
    permissions: [] as string[],
    projects: [] as ProjectInfo[],
    hub: false,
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
      this.user = null;
      this.permissions = [];
      this.projects = [];
      this.hub = false;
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
      this.user = session.user ?? null;
      this.permissions = session.permissions ?? [];
      this.projects = session.projects ?? [];
      this.hub = !!session.project_hub;
      this.connected = this.user != null;
      this.authDown = false;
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
          }
          return;
        }
        this.connected = false;
        if (err instanceof ApiError && err.status === 401) {
          this.user = null;
          this.permissions = [];
          this.error = null;
          return;
        }
        this.error = errorText(err, "网络错误");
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
  },
});
