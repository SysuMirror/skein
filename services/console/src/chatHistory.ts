import { computed, reactive, ref } from "vue";
import type { AgentQuestion, AgentThread, AgentThreadDetail, ThreadWork } from "./coreApi";

export type HistoryThread = AgentThread;

// The user request and the reply can belong to the same event. Show each work once.
export function linkedWorks(thread: AgentThreadDetail | null) {
  const messageIds = new Map<string, string>();
  for (const message of thread?.messages ?? []) {
    if (message.event_id) messageIds.set(message.event_id, message.id);
  }
  const linked = new Map<string, ThreadWork[]>();
  for (const work of thread?.works ?? []) {
    const id = messageIds.get(work.origin_event_id);
    if (!id) continue;
    const tasks = linked.get(id) ?? [];
    tasks.push(work);
    linked.set(id, tasks);
  }
  return linked;
}

export function questionState(question: AgentQuestion | null, answers: string[], text: string) {
  const selection = question?.options.find(option => option.label === answers[0]);
  const needsNote = !!question?.report_id && selection?.decision === "request_changes";
  const complete = question?.report_id
    ? answers.length === 1 && !!selection?.decision && (!needsNote || !!text.trim())
    : !!question && (answers.length > 0 || !!text.trim());
  let submitLabel = "确认并继续";
  if (question?.report_id) {
    submitLabel = selection?.decision === "approve" ? "确认批准方案"
      : selection?.decision === "reject" ? "驳回并取消任务"
        : needsNote ? "确认退回修改" : "请选择处理方式";
  }
  return { complete, needsNote, submitLabel };
}

export function questionLabel(question: AgentQuestion, works: ThreadWork[] = []) {
  if (!question.work_code) return question.question;
  const work = works.find(item => item.code === question.work_code);
  const project = work?.project_title || question.repository || question.project;
  return [question.work_code, project, question.work_title || work?.title].filter(Boolean).join(" · ");
}

interface QuestionCard {
  question: AgentQuestion;
  answers: string[];
  text: string;
  deferred: boolean;
  busy: boolean;
}

/** Keep answers and requests on the original question across polling and conversation switches. */
export function useQuestionQueue() {
  const drafts = new Map<string, QuestionCard>();
  const cards = ref<QuestionCard[]>([]);
  const active = ref<QuestionCard | null>(null);
  const state = computed(() => {
    const card = active.value;
    return questionState(card?.question ?? null, card?.answers ?? [], card?.text ?? "");
  });

  function next() {
    active.value = cards.value.find(card => !card.deferred) ?? null;
  }

  function sync(thread: string, questions: AgentQuestion[] = []) {
    const pending = questions.filter(question => question.thread_id === thread);
    const ids = new Set(pending.map(question => question.id));
    for (const [id, card] of drafts) {
      if (card.question.thread_id === thread && !ids.has(id)) drafts.delete(id);
    }
    cards.value = pending.map(question => {
      const saved = drafts.get(question.id);
      if (saved && saved.question.thread_id === thread) {
        saved.question = question;
        return saved;
      }
      // A plan decision always requires an explicit click, even if an option is recommended.
      const preferred = !question.report_id && question.options.find(item => item.recommended);
      const card = reactive({
        question, answers: preferred ? [preferred.label] : [], text: "", deferred: false, busy: false,
      });
      drafts.set(question.id, card);
      return card;
    });
    if (!active.value || !cards.value.includes(active.value)) next();
  }

  function open(id: string) {
    const card = cards.value.find(item => item.question.id === id);
    if (!card) return false;
    active.value = card;
    card.deferred = false;
    return true;
  }

  function defer(all = false) {
    for (const card of cards.value) {
      if (all || card === active.value) card.deferred = true;
    }
    next();
  }

  function pick(label: string) {
    const card = active.value;
    if (!card || card.busy) return;
    if (!card.question.multi_select) card.answers = [label];
    else if (card.answers.includes(label)) card.answers = card.answers.filter(item => item !== label);
    else card.answers.push(label);
  }

  async function submit(send: typeof import("./coreApi").answerAgentQuestion) {
    const card = active.value;
    if (!card || card.busy || !state.value.complete) return false;
    const { id, thread_id } = card.question;
    card.busy = true;
    try {
      await send(id, { answers: [...card.answers], text: card.text.trim(), thread_id });
      if (drafts.get(id) === card) drafts.delete(id);
      cards.value = cards.value.filter(item => item !== card);
      if (active.value === card) next();
      return true;
    } finally {
      card.busy = false;
    }
  }

  return { cards, active, state, sync, open, defer, pick, submit };
}

export function filterHistory(threads: HistoryThread[], search: string, archived: boolean) {
  const needle = search.trim().toLowerCase();
  return threads.filter(t => {
    if (!archived && t.archived_at) return false;
    return !needle || [t.title, t.summary,
      ...(t.sessions ?? []).map(s => `${s.code} ${s.title}`),
    ].join(" ").toLowerCase().includes(needle);
  });
}
