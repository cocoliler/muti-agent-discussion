"""Deterministic wire format for role prompts, separate from output validation."""

from functools import lru_cache
import json


PROMPT_VERSION = "role-prompt/v7"
SCHEMA_VERSION = "role-output/v3"


def policy_version(request):
    if request.initial_task is None:
        return "default"
    ref = request.initial_task.policy.ref
    return f"{ref.id}/v{ref.version}"


@lru_cache(maxsize=64)
def stable_system(prompt_version, schema_version, policy, role, kind, global_rules, instructions, spec_schema_index):
    header = f"Prompt {prompt_version} | Schema {schema_version} | Policy {policy} | {role}/{kind}"
    lines = (*global_rules, header, *instructions)

    def byte_length(value):
        # The system is a string inside the JSON messages envelope.
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8")) - 2

    schema_size = byte_length(instructions[-1])
    if spec_schema_index is not None:
        schema_size += byte_length(instructions[spec_schema_index])
    role_size = byte_length(instructions[0])
    sizes = (
        ("role_instruction", role_size),
        ("json_schema", schema_size),
        ("system_instructions", sum(map(byte_length, lines)) - schema_size - role_size),
    )
    return "\n".join(lines), sizes


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _ordered_object(data, first=(), nested=None):
    keys = (*[key for key in first if key in data], *sorted(data.keys() - set(first)))
    nested = nested or {}
    return "{" + ",".join(f"{_encode(key)}:{nested[key] if key in nested else _encode(data[key])}"
                          for key in keys) + "}"


def encode_task(request):
    data = request.model_dump(mode="json", exclude_none=True)
    constraints = {}
    if request.participants:
        # Only roles that select or assign peers need the whole team's specialty descriptions.
        route_peers = request.role in {"host", "critic", "reviewer"}
        fields = None if route_peers else {"instance_id", "role", "name"}
        candidates = request.candidate_members()
        constraints["allowed_role_codes"] = [code for code, _ in candidates]
        data["participants"] = [{**p.model_dump(include=fields, exclude_defaults=True), "short_code": code}
                                for code, p in candidates]
    else:
        data.pop("participants")
    if request.active_profile:
        data["active_profile"] = request.active_profile.model_dump(exclude_defaults=True)
    data["allowed_roles"] = sorted(data["allowed_roles"])
    nested = {}
    if request.initial_task:
        task = request.initial_task
        constraints["initial_requirements"] = task.policy.plan(template=task.template).requirements
        initial = data["initial_task"]
        nested["initial_task"] = _ordered_object(initial, ("template", "policy", "evidence"), {
            "evidence": _ordered_object(initial["evidence"], ("required_constraints",)),
        })
    if request.working_review:
        constraints["draft_target_ids"] = sorted(request.working_review.target_ids)
        nested["working_review"] = _ordered_object(data["working_review"],
            ("draft_id", "revision", "product_name", "goals", "constraints"))
    if constraints:
        data["_task_constraints"] = constraints
    # Reorder existing snapshot fields only. Scoped evidence and drafted
    # decisions stay in their original arrays and are rebuilt per task.
    return _ordered_object(data, ("input_version", "user_input", "draft", "initial_outline",
                                  "initial_task", "working_review"), nested)


def retry_messages(messages, diagnostic):
    # Caller owns the immutable-by-convention base messages for this task.
    feedback = {"previous_validation_error": diagnostic}
    if "outside the task snapshot" in diagnostic:
        task = json.loads(messages[-1]["content"])
        feedback["visible_message_seqs"] = [message["seq"] for message in task.get("messages", [])]
        feedback["format_instruction"] = "逐项核对引用，只可使用 visible_message_seqs 中且确实支持该判断的序号。"
    if diagnostic == "output contains a duplicate JSON key":
        feedback["format_instruction"] = "同一 JSON 对象内每个字段只写一次，多个发现放入同一个数组。"
    if diagnostic.startswith("invalid_json at "):
        feedback["format_instruction"] = (
            "重新生成一个完整的 JSON 对象。正文全部放进字符串字段，转义字符串内的双引号、反斜杠和换行。"
            "对象外不写 Markdown 代码围栏或说明，不使用尾随逗号。"
        )
    if diagnostic == "initial_outline exceeded the output token budget":
        feedback["format_instruction"] = (
            "重新生成一个短且完整的 JSON。保留全部必填视图和原文硬约束。每个视图先给一例，"
            "模块和主流程只保留满足需求的最少条目。不扩展可选视图，不复制任务、Schema 或背景材料。"
        )
    if "constraints.unverified" in diagnostic or "constraints.missing" in diagnostic:
        feedback["format_instruction"] = (
            "content.constraints 逐条复制 initial_task.evidence.required_constraints，保持同一 id、原文、"
            "origin、rule_ref 和 source_seqs。其他建议或推断转到 suggestions，不得标为硬约束。"
            "清单为空则直接使用 []。仅当用户原话逐字匹配对应 seq 时，才可提取额外用户硬约束。"
        )
    if "allowed_roles" in diagnostic or "ambiguous role template" in diagnostic:
        task = json.loads(messages[-1]["content"])
        roster = {p["instance_id"]: p for p in task.get("participants", [])}
        candidates = []
        for identity in task["allowed_roles"]:
            member = roster.get(identity)
            candidates.append({k: member[k] for k in ("short_code", "name", "instance_id")} if member
                              else {"instance_id": identity})
        feedback["allowed_members"] = candidates
        feedback["format_instruction"] = (
            "检查 target_roles 和所有 owner_role，从 allowed_members 中逐字复制一个 short_code，"
            "没有 short_code 时复制完整 instance_id。历史复核保持原负责人，不能填写简称或职业模板。"
        )
    return [*messages, {"role": "user", "content": _encode(feedback)}]
