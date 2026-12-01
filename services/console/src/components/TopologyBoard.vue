<script setup lang="ts">
import type {
  Dispatch,
  NodeRecord,
  WorkerRecord,
  Ticket,
} from "../api";
import MeshGraph from "./MeshGraph.vue";

defineProps<{
  nodes: NodeRecord[];
  tickets: Ticket[];
  dispatches: Dispatch[];
  workers: WorkerRecord[];
}>();
</script>

<template>
  <MeshGraph
    :nodes="nodes"
    :tickets="tickets"
    :dispatches="dispatches"
    :workers="workers"
  />
</template>
