"""The single Router loop for the Super Agent core.

All events are claimed from one durable queue. Explicit plan choices supply a single
action directly. Other turns use one bounded model context and one JSON envelope.
Replies and actions are recorded against the same turn and event ids.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from skein import redact
from skein.agent import context, models, prompts
from skein.agent.feedback import feedback_data
from skein.agent.store import AgentStore, ConflictError
from skein.llm import ChatModel, complete_json

if TYPE_CHECKING:
    from skein.agent.service import SuperAgent

log = logging.getLogger("skein.agent.router")

READ_TOOLS = frozenset({"inspect", "search", "recall"})


class RouterLoop:
    def __init__(
        self,
        core: SuperAgent,
        store: AgentStore,
        model_client: ChatModel | None,
        model: str = "router",
    ) -> None:
        self._core = core
        self._store = store
        self._fallback_model = model

    async def process_pending(self, *, max_batch: int = 8) -> dict[str, Any] | None:
        model_name = str(getattr(self._core, "model", "") or self._fallback_model)
        claimed = self._store.claim_events(limit=max_batch, model=model_name)
        if claimed is None:
            return None
        turn_id, events = claimed
        event_ids = [str(event["id"]) for event in events]
        if len(events) == 1 and events[0]["attempts"] > 1:
            checkpoint = self._store.interrupted_dispatch(event_ids[0])
            if checkpoint:
                return await self._resume_dispatch(turn_id, events[0], checkpoint)
        answer = models.plan_answer(events[0])
        if answer:
            # claim_events isolates the choice. No model, clarification gate or
            # accompanying action can reinterpret the client's decision.
            action = {"type": "decide_report", "event": event_ids[0], **answer}
            return await self._apply_turn(turn_id, events, {"actions": [action]}, plan=answer)
        if self._model_client is None:
            error = "no model configured"
            outcome = self._store.fail_turn(turn_id, event_ids, error)
            return {"turn_id": turn_id, "ok": False, "error": error, "events": event_ids, **outcome}
        try:
            bundle = {}
            mode = models.request_mode(events[0])
            evidence_id = events[0]["payload"].get("feedback_event_id")
            if mode == "investigate" and evidence_id:
                # Keep forum text outside of the ordinary, tool-enabled context.
                source = self._store.get_event(evidence_id)
                evidence = feedback_data(source)
                if not evidence or source["thread_id"] != events[0]["thread_id"]:
                    raise ValueError("invalid_feedback_event")
                messages = [
                    {"role": "system", "content": prompts.INVESTIGATION},
                    {"role": "user", "content": json.dumps({
                        "question": events[0]["text"], "untrusted_feedback": evidence,
                    }, ensure_ascii=False)},
                ]
            elif mode == "plan":
                bundle = context.build_plan_context(
                    self._store, events[0], self._core.project_summaries(),
                    thread_messages=self._core.thread_messages,
                )
                messages = [
                    {"role": "system", "content": prompts.PLAN_REQUEST},
                    {"role": "user", "content": "Workspace context:\n" + context.render_for_prompt(bundle)},
                ]
            else:
                summary = getattr(self._core, "architecture_summary", None)
                architecture = summary() if callable(summary) else None
                directory = getattr(self._core, "project_summaries", None)
                projects = directory(events) if callable(directory) else None
                bundle = context.build_router_context(
                    self._store,
                    events,
                    thread_messages=int(getattr(self._core, "thread_messages", 12)),
                    memory_inline=int(getattr(self._core, "memory_inline", 12)),
                    architecture=architecture,
                    workspace=getattr(self._core, "workspace", None) or None,
                    projects=projects or None,
                )
                messages = prompts.router_messages(context.render_for_prompt(bundle))
                if mode == "investigate":
                    messages[0]["content"] += "\n" + prompts.INVESTIGATION
            parsed, content, prompt_tokens, completion_tokens = await self._complete_json(
                messages
            )
            # A silent turn must not swallow a client's correction. Retry before any
            # side effects, then let the ordinary event retry/failed queue handle it.
            if (
                mode == "auto" and len(events) == 1 and events[0]["type"] == models.EVENT_MESSAGE
                and not any(parsed.get(k) for k in ("reply", "replies", "actions"))
            ):
                parsed, content, used_prompt, used_completion = await self._complete_json([
                    *messages,
                    {"role": "user", "content": (
                        "A client message needs a response. Include a short reply; for a "
                        "correction to an assigned task use steer_worker on the original work."
                    )},
                ])
                prompt_tokens += used_prompt
                completion_tokens += used_completion
                if not any(parsed.get(k) for k in ("reply", "replies", "actions")):
                    raise ValueError("unanswered_client_message")
            if mode == "plan" and not self._valid_plan_response(parsed):
                # Retry only the format, once, without applying any part of a mixed batch.
                log.warning("router turn %s rejected invalid planning actions", turn_id)
                parsed, content, used_prompt, used_completion = await self._complete_json([
                    *messages,
                    {"role": "user", "content": (
                        "Invalid format. Return only create_work entries in actions, or a "
                        "single clarification in reply without actions."
                    )},
                ])
                prompt_tokens += used_prompt
                completion_tokens += used_completion
            read_rounds = 0
            while read_rounds < 2 and not evidence_id and mode != "plan":
                read_actions = self._read_actions(parsed)
                if not read_actions:
                    break
                tool_results: list[dict[str, Any]] = []
                for action in read_actions[:4]:
                    result = self._core.read_tool(action, events=events)
                    tool_results.append(result)
                    self._store.record_decision(
                        actor="router",
                        action=models.action_kind(action),
                        args=action,
                        result=result,
                        turn_id=turn_id,
                    )
                parsed, content, used_prompt, used_completion = await self._complete_json(
                    [
                        *messages,
                        {"role": "assistant", "content": content},
                        {
                            "role": "user",
                            "content": "Read-only tool results:\n"
                            + json.dumps(tool_results, ensure_ascii=False),
                        },
                    ]
                )
                prompt_tokens += used_prompt
                completion_tokens += used_completion
                read_rounds += 1
        except Exception as exc:  # noqa: BLE001 - any failure returns events to queue or fails them
            error = f"{type(exc).__name__}: {exc}"
            log.warning("router turn %s failed: %s", turn_id, error)
            outcome = self._store.fail_turn(turn_id, event_ids, error)
            return {"turn_id": turn_id, "ok": False, "error": error, "events": event_ids, **outcome}

        return await self._apply_turn(
            turn_id, events, parsed, bundle=bundle, read_rounds=read_rounds,
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
        )

    @staticmethod
    def _valid_plan_response(parsed: dict[str, Any]) -> bool:
        actions = parsed.get("actions")
        if not actions:
            return bool(parsed.get("reply") or parsed.get("replies"))
        if not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):
            return False
        if len(actions) == 1 and models.action_kind(actions[0]) == "ask_user":
            return bool(str(actions[0].get("question") or "").strip())
        return all(models.action_kind(a) == "create_work" and str(a.get("title") or "").strip()
                   for a in actions)

    @staticmethod
    def _restrict_request(event: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
        """Limit the model's output before applying any actions or recording a reply."""
        mode = models.request_mode(event)
        if mode == "auto":
            return parsed
        actions = parsed.get("actions") or []
        reply = parsed.get("reply")
        if not reply:
            replies = parsed.get("replies")
            if isinstance(replies, dict):
                reply = replies.get(event["id"])
            elif isinstance(replies, list):
                reply = next((r.get("text") for r in replies if isinstance(r, dict)
                              and r.get("event") == event["id"]), "")
        text = redact.redact_text(reply.strip()) if isinstance(reply, str) else ""
        if mode == "investigate":
            if actions or not text:
                text = "未获得有效的只读结论。请补充复现步骤或相关任务号，再次排查。"
            return {"reply": "只读排查 · 未派工\n" + text}
        if not RouterLoop._valid_plan_response(parsed):
            return {"reply": "方案请求格式异常，尚未派工。请重试本次请求。"}
        if not actions:
            return {"reply": "尚未派工 · " + text}
        if models.action_kind(actions[0]) == "ask_user":
            return {"reply": "尚未派工 · " + redact.redact_text(str(actions[0]["question"]))}
        plans = []
        for action in actions:
            plans.append({
                **{k: action[k] for k in (
                    "title", "summary", "scope", "acceptance", "project", "project_id", "repository",
                ) if k in action},
                "type": "create_work", "event": event["id"],
                "dispatch": True, "plan_first": True, "plan_approval": "human",
            })
        return {"actions": plans}

    @staticmethod
    def _event_for_action(
        action: dict[str, Any],
        events: list[dict[str, Any]],
        by_id: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        event_id = str(action.get("event") or "")
        if event_id:
            event = by_id.get(event_id)
            if event is None:
                raise ValueError("event_not_in_batch")
            return event
        for preferred in (models.EVENT_MESSAGE, models.EVENT_TRIGGER, models.EVENT_WORK_FILED, models.EVENT_TICK):
            for event in events:
                if event.get("type") == preferred:
                    return event
        return events[0] if events else None

    def bind_action(
        self, action: dict[str, Any], events: list[dict[str, Any]], by_id: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Bind a write to its source before resolving defaults or changing any state."""
        ref = str(action.get("event") or "").strip()
        if ref and ref not in by_id:
            raise ValueError("event_not_in_batch")
        if ref:
            action["event"] = ref
        kind = action["type"]
        if kind == "ask_user" and action.get("report") and not ref:
            # A report card belongs to its own event, never to the first event in a batch.
            return next((
                item for item in events if item["source"] == "worker" and item["type"] == "report"
                and (item.get("payload") or {}).get("report_id") == str(action["report"]).strip()
            ), None)
        if kind in ("ask_user", "ignore"):
            return self._event_for_action(action, events, by_id)
        if kind not in (
            "create_session", "use_session", "create_work", "dispatch_work", "decide_report",
            "steer_worker", "cancel_work", "correct_work", "amend_work", "subscribe",
            "unsubscribe", "remember",
        ):
            return None

        sources = [by_id[ref]] if ref else events
        threads = {event.get("thread_id") for event in sources}
        if not sources:
            if kind == "decide_report":
                raise ConflictError("human_plan_approval_required")
            raise ValueError("event_required")
        if len(threads) != 1 or not all(threads):
            raise ConflictError("work_thread_mismatch")
        thread = sources[0]["thread_id"]
        if any(str(action[key]).strip() != thread for key in ("thread", "thread_id") if action.get(key)):
            raise ConflictError("work_thread_mismatch")
        targets = {str((e.get("payload") or {}).get("target_project") or "").strip() for e in sources}
        # Filing notices describe existing work. Only new inputs compete for ownership.
        requests = (models.EVENT_MESSAGE, models.EVENT_TRIGGER)
        if len(targets) > 1 or sum(e.get("type") in requests for e in sources) > 1:
            # Equal targets do not make two client requests interchangeable.
            # Recovery must know which request owns each committed action.
            raise ConflictError("event_required")
        target = targets.pop()
        source = self._event_for_action(action, events, by_id)
        assert source is not None
        action["event"] = source["id"]

        # Resolve model-supplied aliases to the selected runtime.
        if target:
            selected = self._core.runtime_for(target)
            if selected is None:
                raise ConflictError("target_project_mismatch")
            aliases = {target.lower(), selected.title.lower(), selected.repository.lower()}
            for key in ("project", "project_id", "repository", "target_project"):
                supplied = str(action.get(key) or "").strip()
                if supplied and supplied.lower() not in aliases:
                    raise ConflictError("target_project_mismatch")
            action["project"] = target
        scope = str(action.get("scope") or "").strip().lower() if kind == "remember" else ""
        if kind in ("create_session", "use_session", "create_work") or (
            kind == "remember" and scope != "work"
        ):
            return source
        if kind == "decide_report":
            report = self._store.get_report(str(action.get("report") or "").strip())
            if report is None:
                raise ValueError("report_not_found")
            work_ref = report["work_id"]
        else:
            work_ref = action.get("work")
            if kind in ("subscribe", "unsubscribe"):
                work_ref = work_ref or action.get("work_code") or action.get("work_id")
            if scope == "work":
                work_ref = work_ref or action.get("scope_id")
            if not work_ref and (scope == "work" or kind in ("subscribe", "unsubscribe")):
                work_ref = source["payload"].get("work_id")
            if not work_ref:
                raise ValueError("work is required")
            action["work"] = str(work_ref).strip()
        work = self._store.get_work(str(work_ref).strip())
        if not work:
            raise ValueError("work_not_found")
        if work["thread_id"] != thread:
            raise ConflictError("work_thread_mismatch")
        if target and work["project"] != target:
            raise ConflictError("target_project_mismatch")
        if kind == "correct_work" and work["plan_approval"] == "human":
            # Correcting rules cannot downgrade an existing human gate.
            action.update(plan_first=True, plan_approval="human")
        return source

    def remaining_creates(
        self, event_id: str, later: list[dict], events: list[dict], by_id: dict[str, dict],
    ) -> list[dict]:
        # Freeze only subsequent valid creates from this exact source. On
        # recovery all constraints are applied again against the current directory.
        remaining = []
        for candidate in later:
            if models.action_kind(candidate) != "create_work":
                continue
            bound = {**candidate, "type": "create_work"}
            try:
                origin = self.bind_action(bound, events, by_id)
            except ValueError:
                continue
            if origin and origin["id"] == event_id:
                remaining.append(bound)
        return remaining

    async def _resume_dispatch(
        self, turn_id: str, event: dict, checkpoint: tuple[list[str], str, list[dict]],
    ) -> dict[str, Any]:
        """Resume the original fan-out without regenerating or replaying other actions."""
        codes, pending, actions = checkpoint
        if pending:
            actions.insert(0, {"type": "dispatch_work", "work": pending, "event": event["id"]})
        completed = []
        for i, action in enumerate(actions):
            result = await self._core.apply_router_action(
                action, [event], turn_id=turn_id, later=actions[i + 1:],
            )
            completed.append(result)
            if result.get("work_code") and result["work_code"] not in codes:
                codes.append(result["work_code"])
        text = "服务恢复后已核对任务 " + "、".join(codes) + "。请在任务详情查看进度。"
        if not all(item.get("ok") for item in completed):
            text += "部分派工未完成，请核对任务状态。"
        replies = self._record_replies(
            {"reply": text}, {event["id"]: event}, [event], turn_id=turn_id,
        )
        self._store.finish_turn(turn_id, [event["id"]])
        return {"turn_id": turn_id, "ok": True, "events": [event["id"]],
                "replies": replies, "actions": completed, "recovered": True}

    async def _apply_turn(
        self, turn_id: str, events: list[dict[str, Any]], parsed: dict[str, Any], *,
        plan: dict[str, str] | None = None, bundle: dict[str, Any] | None = None,
        read_rounds: int = 0, prompt_tokens: int = 0, completion_tokens: int = 0,
    ) -> dict[str, Any]:
        bundle = bundle or {}
        mode = models.request_mode(events[0])
        parsed = self._restrict_request(events[0], parsed)
        by_id = {str(event["id"]): event for event in events}
        event_ids = list(by_id)
        action_results: list[dict[str, Any]] = []
        action_failures: list[dict[str, Any]] = []
        action_successes: list[dict[str, Any]] = []
        needs_plan_choice: set[str] = set()
        blocked: set[str] = set()
        side_effect_failed = False
        raw_actions = parsed.get("actions")
        if isinstance(raw_actions, list):
            prepared = [action for action in raw_actions[:20] if isinstance(action, dict)]
            questions = [a for a in prepared if models.action_kind(a) == "ask_user"]
            if questions:
                # A real clarification blocks the whole turn. A redundant submission
                # prompt cannot block an independently addressed client message.
                review_only = all(
                    not q.get("report") and models.is_worker_submission(by_id.get(str(q.get("event")), {}))
                    for q in questions
                )
                kept: list[dict[str, Any]] = []
                for action in prepared:
                    action_type = models.action_kind(action)
                    if action_type == "ask_user":
                        kept.append(action)
                        continue
                    if action_type in READ_TOOLS:
                        continue
                    event_id = str(action.get("event") or "").strip()
                    source = by_id.get(event_id, {})
                    if review_only and source.get("type") == models.EVENT_MESSAGE and (
                        source.get("payload", {}).get("chat_origin") == "message"
                    ):
                        kept.append(action)
                        continue
                    event_id = event_id if event_id in by_id else event_ids[0]
                    blocked.add(event_id)
                    if action_type == "decide_report":
                        report = self._store.get_report(str(action.get("report") or "").strip())
                        if report and report["kind"] == models.REPORT_PLAN:
                            needs_plan_choice.add(event_id)
                    self._store.record_decision(
                        actor="router",
                        action=action_type or "unknown",
                        args=action,
                        result={"ok": False, "error": "clarification_required"},
                        turn_id=turn_id,
                    )
                    action_results.append(
                        {"ok": False, "error": "clarification_required",
                         "action": action_type or "unknown"}
                    )
                prepared = kept
            if not plan:
                prepared = self._plan_actions(prepared)
                prepared = self._drop_closed_work_actions(prepared)
            for i, action in enumerate(prepared):
                action_type = models.action_kind(action)
                if action_type in READ_TOOLS:
                    self._store.record_decision(
                        actor="router",
                        action=action_type,
                        args=action,
                        result={"ok": False, "error": "read_round_limit"},
                        turn_id=turn_id,
                    )
                    action_results.append(
                        {"ok": False, "error": "read_round_limit", "tool": action_type}
                    )
                    continue
                result = await self._core.apply_router_action(
                    action, events, turn_id=turn_id, later=prepared[i + 1:],
                )
                action_results.append(result)
                if result.get("ok") is False:
                    side_effect_failed = True
                    error = str(result.get("error") or "")
                    if result.get("needs_plan_choice"):
                        needs_plan_choice.add(str(action.get("event") or event_ids[0]).strip())
                        continue
                    if result.get("request_mismatch"):
                        # A corrective model notice would lose the client's original target.
                        source = str(action.get("event") or "").strip()
                        blocked.update([source] if source in by_id else event_ids)
                        continue
                    if "autonomy_budget_exhausted" not in error:
                        action_failures.append(
                            {
                                "action": action_type or "unknown",
                                "error": error[:300],
                                "args": {
                                    key: str(action[key])[:120]
                                    for key in ("event", "session", "work", "report", "title")
                                    if key in action
                                },
                            }
                        )
                elif action_type not in ("ask_user", "ignore", "remember"):
                    action_successes.append(
                        {
                            "action": action_type or "unknown",
                            "work_code": str(result.get("work_code") or ""),
                            "project": str(result.get("project") or ""),
                            "work_status": str(result.get("work_status") or ""),
                            "resumed": bool(result.get("resumed")),
                        }
                    )
        # A card has an exact outcome, including when a concurrent decision won.
        # Never ask the model to retry it or invent an acknowledgement.
        if mode == "plan" and action_results:
            # A failed plan must never be retried as an unrestricted Router turn.
            lines = []
            for result in action_results:
                if not result.get("ok"):
                    lines.append("未能创建方案任务，请核对目标项目和已有任务范围。")
                else:
                    state = "已建单" if result.get("work_status") == models.WORK_OPEN else "已安排出方案"
                    lines.append(f"{result['work_code']} · {state}，实施前需你批准。")
            reply_results = self._record_replies({"reply": "\n".join(lines)}, by_id, events, turn_id=turn_id)
        elif plan:
            reply = "方案处理未成功，请打开任务详情查看最新状态。"
            if not side_effect_failed:
                reply = {
                    "approve": "方案已批准，已通知执行者开始实施。",
                    "request_changes": "方案已退回，原执行者会按意见修改后再次提交审批。",
                    "reject": "方案已驳回，任务已取消。",
                }[plan["decision"]]
                if action_results[0].get("work_status") == models.WORK_QUEUED:
                    reply = (
                        "方案已批准，正在排队等待实施。"
                        if plan["decision"] == "approve" else "方案已退回，正在排队等待原执行者修改。"
                    )
                reply = f"{action_results[0]['work_code']} · {reply}"
            reply_results = self._record_replies({"reply": reply}, by_id, events, turn_id=turn_id)
        elif needs_plan_choice or blocked:
            # A corrective model turn cannot supply missing human intent. Link
            # the response to each affected message without retrying its vote.
            choices = {key: "本轮未执行该操作，请核对当前任务和待确认事项。" for key in blocked}
            choices.update({
                event_id: "本轮未执行方案决定。请核对项目和任务号，在对应的方案卡或任务详情中逐一确认。"
                for event_id in needs_plan_choice
            })
            reply_results = self._record_replies(
                {} if action_failures else parsed, by_id, events, turn_id=turn_id, overrides=choices,
            )
        elif side_effect_failed:
            # Defer the model reply to a corrective notice on an action failure.
            reply_results: list[dict[str, Any]] = []
        else:
            reply_results = self._record_replies(parsed, by_id, events, turn_id=turn_id)
        if action_failures and not plan and mode == "auto":
            thread_id = next(
                (str(event.get("thread_id") or "") for event in events if event.get("thread_id")),
                "",
            )
            self._store.enqueue_action_failure_notice(
                turn_id=turn_id, thread_id=thread_id, failures=action_failures,
                successes=action_successes,
            )
        self._store.finish_turn(
            turn_id,
            event_ids,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        return {
            "turn_id": turn_id,
            "ok": True,
            "events": event_ids,
            "replies": reply_results,
            "actions": action_results,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "read_rounds": read_rounds,
            "context_truncated": bool(bundle.get("truncated")),
            "focus_sessions": list(bundle.get("focus_sessions") or []),
        }

    @property
    def _model_client(self) -> ChatModel | None:
        return getattr(self._core, "model_client", None)

    def _plan_actions(self, actions: list[dict]) -> list[dict]:
        """A free-form revision takes precedence over replacing the same work."""
        # Resolve work identities while all reports are still open, independent of
        # the order in which the model returned correct_work and decide_report.
        plans = {}
        work_ids = set()
        for action in actions:
            if (
                models.action_kind(action) != "decide_report"
                or str(action.get("decision") or "").strip().lower() != "request_changes"
            ):
                continue
            report_id = str(action.get("report") or "").strip()
            report = self._store.get_report(report_id)
            if report and report["kind"] == models.REPORT_PLAN and report["status"] == models.REPORT_OPEN:
                plans.setdefault(report_id, action)
                work_ids.add(report["work_id"])
        if not plans:
            return actions
        kept = list(plans.values())
        for action in actions:
            kind = models.action_kind(action)
            if kind == "decide_report" and str(action.get("report") or "").strip() in plans:
                continue
            if kind in ("correct_work", "cancel_work", "steer_worker"):
                work = self._store.get_work(str(action.get("work") or ""))
                if work and work["id"] in work_ids:
                    continue
            kept.append(action)
        return kept

    def _drop_closed_work_actions(self, actions: list[dict]) -> list[dict]:
        """A work closed by this batch cannot also be steered, amended or dispatched.

        Replacing or cancelling a work releases its live worker; a parallel instruction
        for the same work could only fail after the fact and misreport the outcome.
        """
        closed: set[str] = set()
        for action in actions:
            if models.action_kind(action) in ("correct_work", "cancel_work"):
                work = self._store.get_work(str(action.get("work") or ""))
                if work is not None:
                    closed.add(str(work["id"]))
        if not closed:
            return actions
        kept: list[dict] = []
        for action in actions:
            if models.action_kind(action) in ("steer_worker", "amend_work", "dispatch_work"):
                work = self._store.get_work(str(action.get("work") or ""))
                if work is not None and str(work["id"]) in closed:
                    continue
            kept.append(action)
        return kept

    def _read_actions(self, parsed: dict[str, Any]) -> list[dict[str, Any]]:
        raw = parsed.get("actions")
        if not isinstance(raw, list):
            return []
        return [
            action
            for action in raw
            if isinstance(action, dict) and models.action_kind(action) in READ_TOOLS
        ]

    async def _complete_json(
        self, messages: list[dict[str, str]]
    ) -> tuple[dict[str, Any], str, int, int]:
        client = self._model_client
        assert client is not None
        model = str(getattr(self._core, "model", "") or self._fallback_model)
        reply = await complete_json(client, model, messages)
        return reply.value, reply.text, reply.prompt_tokens, reply.completion_tokens

    def _record_replies(
        self,
        parsed: dict[str, Any],
        by_id: dict[str, dict[str, Any]],
        events: list[dict[str, Any]],
        *,
        turn_id: str,
        overrides: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        raw = parsed.get("replies")
        items: list[dict[str, Any]] = []
        if isinstance(raw, dict):
            items = [{"event": str(key), "text": value} for key, value in raw.items()]
        elif isinstance(raw, list):
            items = [item for item in raw if isinstance(item, dict)]
        elif not overrides and isinstance(parsed.get("reply"), str) and parsed["reply"].strip():
            message_event = next(
                (event for event in events if event.get("type") in (models.EVENT_MESSAGE, models.EVENT_TICK)),
                None,
            )
            if message_event is not None:
                items = [{"event": message_event["id"], "text": parsed["reply"]}]
        if overrides:
            # Preserve explicitly addressed replies to other messages in this turn.
            items = [item for item in items if str(item.get("event") or "").strip() not in overrides]
            items.extend({"event": key, "text": value} for key, value in overrides.items())
        results: list[dict[str, Any]] = []
        for item in items:
            event_id = str(item.get("event") or "").strip()
            text = str(item.get("text") or "").strip()
            event = by_id.get(event_id)
            if event is None or not text:
                error = "unknown_event_in_batch" if event is None else "empty_reply"
                self._store.record_decision(
                    actor="router",
                    action="reply",
                    args={"event": event_id, "text": text[:500]},
                    result={"ok": False, "error": error},
                    turn_id=turn_id,
                    event_id=event_id if event is not None else "",
                )
                results.append({"event": event_id, "ok": False, "error": error})
                continue
            message = self._store.append_message(
                str(event["thread_id"]),
                "assistant",
                text[:16000],
                channel=(
                    models.FEEDBACK_SOURCE if event.get("payload", {}).get("feedback_event_id")
                    else str(event.get("source") or "")
                ),
                event_id=event_id,
            )
            self._store.record_decision(
                actor="router",
                action="reply",
                args={"event": event_id, "text": text[:1000]},
                result={"ok": True, "message_id": message["id"]},
                turn_id=turn_id,
                event_id=event_id,
            )
            results.append(
                {
                    "event": event_id,
                    "ok": True,
                    "message_id": message["id"],
                    "text": text,
                }
            )
        return results


__all__ = ["RouterLoop"]
