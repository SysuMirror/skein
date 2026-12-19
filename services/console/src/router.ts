import { createRouter, createWebHashHistory } from "vue-router";
import HomeView from "./views/HomeView.vue";
import AboutView from "./views/AboutView.vue";
import AgentView from "./views/AgentView.vue";
import CoreChatView from "./views/CoreChatView.vue";
import CoreWorksView from "./views/CoreWorksView.vue";
import CoreMemoriesView from "./views/CoreMemoriesView.vue";
import CoreActivityView from "./views/CoreActivityView.vue";
import ConnectorsView from "./views/ConnectorsView.vue";
import TicketsView from "./views/TicketsView.vue";
import TicketDetailView from "./views/TicketDetailView.vue";
import SignalsView from "./views/SignalsView.vue";
import FleetView from "./views/FleetView.vue";
import WorkersView from "./views/WorkersView.vue";
import NodesView from "./views/NodesView.vue";
import EventsView from "./views/EventsView.vue";
import CallsView from "./views/CallsView.vue";

export const router = createRouter({
  history: createWebHashHistory(import.meta.env.BASE_URL),
  routes: [
    { path: "/", redirect: "/inbox" },
    { path: "/today", redirect: "/inbox" },
    { path: "/inbox", component: HomeView },
    { path: "/agent/:session?", component: AgentView },
    { path: "/core", redirect: "/core/chat" },
    { path: "/core/chat", component: CoreChatView },
    { path: "/core/works/:ref?", component: CoreWorksView },
    { path: "/core/memories", component: CoreMemoriesView },
    { path: "/core/activity", component: CoreActivityView },
    { path: "/about", component: AboutView },
    { path: "/tickets", component: TicketsView },
    { path: "/tickets/:id", component: TicketDetailView },
    { path: "/signals", component: SignalsView },
    { path: "/fleet", component: FleetView },
    { path: "/workers", component: WorkersView },
    { path: "/workers/:id", component: WorkersView },
    { path: "/nodes", component: NodesView },
    { path: "/nodes/:id", component: NodesView },
    { path: "/events", component: EventsView },
    { path: "/calls", component: CallsView },
    { path: "/connectors", component: ConnectorsView },
  ],
});
