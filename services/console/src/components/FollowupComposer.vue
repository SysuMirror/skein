<script setup lang="ts">
import { computed, ref } from "vue";
import { useMessage } from "naive-ui";
import { ApiError, followupTicket } from "../api";

/**
 * Console follow-up: turns the operator's note into a console trigger on the ticket's
 * thread and steers the worker. One client_id per draft, so a retry of the same text is
 * idempotent (the server replays the same trigger) instead of double-sending.
 */
const props = defineProps<{
  ticketId: string;
  ticketCode?: string;
  disabled?: boolean;
}>();

const emit = defineEmits<{
  sent: [created: boolean];
}>();

const message = useMessage();
const text = ref("");
const sending = ref(false);
const pendingNote = ref("");
const error = ref<string | null>(null);
let clientId = newClientId();

const canSend = computed(
  () => !props.disabled && !sending.value && text.value.trim().length > 0,
);

function newClientId(): string {
  const uuid =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `console-${uuid}`.slice(0, 64);
}

async function send() {
  if (!canSend.value || !props.ticketId) return;
  sending.value = true;
  error.value = null;
  pendingNote.value = "";
  try {
    const result = await followupTicket(props.ticketId, {
      text: text.value.trim(),
      client_id: clientId,
    });
    if (result.created) {
      message.success("已交给执行，等它完成后再验收");
    } else {
      message.info("这条要求之前已经记录过了");
    }
    text.value = "";
    clientId = newClientId();
    emit("sent", result.created);
  } catch (err) {
    if (err instanceof ApiError) {
      if (err.status === 503) {
        // The trigger is recorded; the worker just is not reachable right now.
        // Keep the draft and the client_id so 重试 replays the same trigger.
        pendingNote.value = "这条要求已经记录，执行端暂时收不到；点「重试」或稍后再发一次。";
        return;
      }
      if (err.status === 409 && err.message === "ticket_closed") {
        error.value = "这张单已经结束，不能再补充要求。";
        return;
      }
      if (err.status === 422) {
        error.value = "先写一句要补充的要求。";
        return;
      }
    }
    error.value = err instanceof Error && err.message ? err.message : "发送失败，稍后再试";
  } finally {
    sending.value = false;
  }
}
</script>

<template>
  <div class="followup">
    <p class="followup__hint">
      补充一句要求，会作为这条线索上的新消息交给执行；执行完成后回到待验收。
    </p>
    <div class="followup__row">
      <textarea
        v-model="text"
        class="followup__input"
        rows="2"
        placeholder="例如：把按钮的位置再上移 8 像素"
        :disabled="disabled"
        @keydown.enter.exact.prevent="send"
      ></textarea>
      <button type="button" class="followup__send" :disabled="!canSend" @click="send">
        {{ pendingNote ? "重试" : sending ? "发送中" : "补充要求" }}
      </button>
    </div>
    <p v-if="pendingNote" class="followup__pending" role="status">{{ pendingNote }}</p>
    <p v-if="error" class="followup__error" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.followup {
  width: 100%;
  font-size: 13px;
}

.followup__hint {
  margin: 0 0 8px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.followup__row {
  display: flex;
  gap: 8px;
  align-items: stretch;
}

.followup__input {
  flex: 1 1 auto;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--line);
  background: rgba(4, 6, 14, 0.8);
  color: var(--text);
  font: inherit;
  line-height: 1.6;
  resize: vertical;
}

.followup__input:focus-visible {
  outline: 1px solid var(--cyan);
  outline-offset: 0;
}

.followup__input:disabled {
  opacity: 0.5;
}

.followup__send {
  flex: 0 0 auto;
  padding: 8px 14px;
  border: 1px solid var(--cyan);
  background: var(--cyan);
  color: #041018;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  align-self: flex-end;
}

.followup__send:hover:not(:disabled) {
  background: #7ae6f4;
}

.followup__send:disabled {
  opacity: 0.45;
  cursor: default;
}

.followup__pending {
  margin: 8px 0 0;
  color: var(--warn);
  font-size: 12px;
  line-height: 1.6;
}

.followup__error {
  margin: 8px 0 0;
  color: var(--bad);
  font-size: 12px;
  line-height: 1.6;
}

@media (max-width: 760px) {
  .followup__row {
    flex-direction: column;
  }

  .followup__send {
    align-self: flex-end;
  }
}
</style>
