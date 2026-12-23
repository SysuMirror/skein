<script setup lang="ts">
import {
  PhArchive, PhArrowClockwise, PhArrowRight, PhArrowUp, PhCaretRight, PhChartLine,
  PhChatCircleDots, PhCheck, PhCheckCircle, PhCheckSquare, PhCircleHalf,
  PhCaretLeft, PhDotsThree, PhFunnelSimple, PhUserCircle, PhFolder, PhGitBranch, PhHourglassMedium, PhInfo, PhLink, PhListBullets,
  PhMagnifyingGlass, PhMoon, PhNotebook, PhPencilSimple, PhPlay, PhPlus, PhPushPin,
  PhSidebarSimple, PhSignOut, PhSun, PhTray, PhWarningCircle, PhX, PhXCircle,
} from "@phosphor-icons/vue";

const icons = {
  back: PhCaretLeft, more: PhDotsThree, filter: PhFunnelSimple, account: PhUserCircle,
  chat: PhChatCircleDots, works: PhCheckSquare, memory: PhNotebook, activity: PhChartLine,
  sun: PhSun, moon: PhMoon, info: PhInfo, logout: PhSignOut, panel: PhSidebarSimple,
  compose: PhPencilSimple, edit: PhPencilSimple, archive: PhArchive, refresh: PhArrowClockwise,
  search: PhMagnifyingGlass, add: PhPlus, close: PhX, right: PhCaretRight, send: PhArrowUp,
  trace: PhGitBranch, folder: PhFolder, run: PhCircleHalf, failed: PhXCircle, waiting: PhHourglassMedium,
  released: PhCheckCircle, submitted: PhTray, active: PhCircleHalf, check: PhCheck,
  warning: PhWarningCircle, link: PhLink, pin: PhPushPin, play: PhPlay, next: PhArrowRight,
  list: PhListBullets, inbox: PhTray,
};

defineProps<{
  name: keyof typeof icons | "flock";
  size?: number;
  weight?: "regular" | "duotone" | "fill" | "bold";
}>();
</script>

<template>
  <svg v-if="name === 'flock'" viewBox="0 0 36 36" :width="size || 20" :height="size || 20"
    aria-hidden="true" class="symbol">
    <path fill="#ff9561" d="M1 9 16 13 20 23Z"/>
    <path fill="#cb4016" d="M7 31 14 17 20 23Z"/>
    <path fill="#f45a23" d="M7 31 12 14 29 2 20 23Z"/>
    <path fill="#ff8651" d="M16 20 29 11 35 14 29 15 20 23Z"/>
    <path fill="#9f3018" d="M16 20 20 23 7 31Z"/>
  </svg>
  <component v-else :is="icons[name]" :size="size || 18" :weight="weight || 'regular'"
    class="symbol" aria-hidden="true" />
</template>

<style scoped>
.symbol { flex: none; vertical-align: middle; }
</style>
