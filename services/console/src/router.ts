import { createRouter, createWebHashHistory } from "vue-router";
import ChatView from "./views/ChatView.vue";
import WorksView from "./views/WorksView.vue";
import MemoriesView from "./views/MemoriesView.vue";
import ActivityView from "./views/ActivityView.vue";
import AboutView from "./views/AboutView.vue";

export const router = createRouter({
  history: createWebHashHistory(import.meta.env.BASE_URL),
  routes: [
    { path: "/", redirect: "/chat" },
    { path: "/chat/:threadId?", component: ChatView },
    { path: "/works/:ref?", component: WorksView },
    { path: "/memories", component: MemoriesView },
    { path: "/activity", component: ActivityView },
    { path: "/about", component: AboutView },
    { path: "/:pathMatch(.*)*", redirect: "/chat" },
  ],
});
