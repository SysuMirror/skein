import { createRouter, createWebHashHistory } from "vue-router";
import ChatView from "./views/ChatView.vue";

export const router = createRouter({
  history: createWebHashHistory(import.meta.env.BASE_URL),
  routes: [
    { path: "/", redirect: "/chat" },
    { path: "/projects", component: () => import("./views/ProjectsView.vue") },
    { path: "/chat/:threadId?", component: ChatView },
    { path: "/works/:ref?", component: () => import("./views/WorksView.vue") },
    { path: "/memories", component: () => import("./views/MemoriesView.vue") },
    { path: "/activity", component: () => import("./views/ActivityView.vue") },
    { path: "/about", component: () => import("./views/AboutView.vue") },
    { path: "/:pathMatch(.*)*", redirect: "/chat" },
  ],
});
