"""Role snapshots keep model policy separate from addressable team members."""

import json
import unittest
from pathlib import Path

import httpx
from pydantic import ValidationError

from backend.roles.contracts import RoleRequest, build_messages, validate_output
from backend.initial_drafts.generation import InitialDraftTask
from backend.initial_drafts.policy import DEFAULT_DRAFT_POLICY
from backend.initial_drafts.template import DEFAULT_SOFTWARE_TEMPLATE
from backend.initial_drafts.validation import EvidenceContext
from backend.roles.provider import Completion, DeepSeekProvider, ProviderError
from backend.roles.prompt_builder import retry_messages
from backend.roles.runner import RoleRunner
from backend.roles.simulation import SimulationProvider


FIRST = "agent_" + "a" * 32
SECOND = "agent_" + "b" * 32


def request(role, **fields):
    return RoleRequest.model_validate({
        "role": role, "session_id": "session", "logical_task_id": "task", "input_version": 1,
        "topic_id": "T1", "user_input": "预约场馆", "allowed_roles": [FIRST, SECOND],
        "participants": [{"instance_id": key, "role": "architect", "name": name}
                         for key, name in ((FIRST, "容量专家"), (SECOND, "接口专家"))],
        **fields,
    })


def initial_request():
    evidence = EvidenceContext(session_id="session", input_version=1, visible_source_seqs=(1,),
                               confirmed_source_seqs=(1,))
    initial = InitialDraftTask(snapshot_ref="pinned", template=DEFAULT_SOFTWARE_TEMPLATE,
                               policy=DEFAULT_DRAFT_POLICY, evidence=evidence)
    return request("host", kind="initial_outline", initial_task=initial,
                   messages=[{"session_id": "session", "input_version": 1, "seq": 1, "role": "user",
                              "text": "目标：预约场馆。目标用户：学生。范围：只预订空闲时段。"}])


def agenda(targets):
    return json.dumps({"text": "核对两位专家的关注点", "source_seqs": [], "action": "DISCUSS",
                       "topic_id": "T1", "target_roles": targets, "questions": [], "issue_ids": []})


class ProfileRoleTests(unittest.IsolatedAsyncioTestCase):
    def test_host_can_dispatch_both_and_rejects_an_ambiguous_template(self):
        snapshot = request("host")
        self.assertEqual(validate_output(snapshot, agenda([SECOND, FIRST])).target_roles, [SECOND, FIRST])
        with self.assertRaises(ValueError):
            validate_output(snapshot, agenda(["architect"]))
        with self.assertRaises(ValueError):
            validate_output(snapshot, agenda(["agent_" + "c" * 32]))

    def test_current_topic_accepts_short_code_or_unique_name_and_rejects_other_references(self):
        snapshot = request("host", allowed_roles=[SECOND])
        self.assertEqual(validate_output(snapshot, agenda(["member_2"])).target_roles, [SECOND])
        self.assertEqual(validate_output(snapshot, agenda(["接口专家"])).target_roles, [SECOND])
        for invalid in [FIRST, "member_1", "容量专家", "architect", "scribe", "member_99"]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_output(snapshot, agenda([invalid]))
        both = request("host", participants=[{"role": "architect", "instance_id": key, "name": "同名专家"}
                                             for key in (FIRST, SECOND)])
        with self.assertRaises(ValueError):
            validate_output(both, agenda(["同名专家"]))
        self.assertEqual(validate_output(both, agenda(["member_2", "member_1"])).target_roles, [SECOND, FIRST])
        system, data = build_messages(both)
        roster = json.loads(data["content"])["participants"]
        self.assertEqual([(p["short_code"], p["instance_id"], p["name"]) for p in roster],
                         [("member_1", FIRST, "同名专家"), ("member_2", SECOND, "同名专家")])
        schema = json.loads(system["content"].splitlines()[-1])
        self.assertNotIn("anyOf", schema["properties"]["target_roles"]["items"])

    def test_profile_data_is_scoped_to_the_user_message_and_cache_prefix_is_shared(self):
        first = request("architect", instance_id=FIRST, active_profile={"name": "容量专家", "focus": ["并发"]})
        second = request("architect", instance_id=SECOND, active_profile={"name": "接口专家", "focus": ["兼容"]})
        independent_reply = {"role": "architect", "instance_id": SECOND, "text": "答复",
                             "basis": "assumption", "source_seqs": []}
        with self.assertRaisesRegex(ValueError, "assigned instance_id"):
            validate_output(first, json.dumps(independent_reply))
        first_system, first_data = build_messages(first)
        second_system, second_data = build_messages(second)
        self.assertEqual(first_system, second_system)
        self.assertNotIn("容量专家", first_system["content"])
        self.assertEqual(json.loads(first_data["content"])["active_profile"]["focus"], ["并发"])
        self.assertEqual(json.loads(second_data["content"])["instance_id"], SECOND)
        roster = [{"instance_id": FIRST, "role": "architect", "name": "容量专家", "focus": ["只给调度者"]}]
        member = request("architect", instance_id=FIRST, allowed_roles=[FIRST], participants=roster)
        host = request("host", allowed_roles=[FIRST], participants=roster)
        self.assertNotIn("只给调度者", build_messages(member)[1]["content"])
        self.assertIn("只给调度者", build_messages(host)[1]["content"])

    def test_owner_retry_repeats_authorized_codes_names_and_ids_only(self):
        snapshot = request("host", allowed_roles=[SECOND], instance_id="host",
                           active_profile={"name": "主持", "custom_instructions": "private"})
        for diagnostic in ("objection owner_role outside the topic's allowed_roles", "ambiguous role template"):
            feedback = json.loads(retry_messages(build_messages(snapshot), diagnostic)[-1]["content"])
            self.assertEqual(feedback["allowed_members"], [{"short_code": "member_2", "name": "接口专家",
                                                          "instance_id": SECOND}])
            self.assertIn("short_code", feedback["format_instruction"])
            self.assertNotIn("private", json.dumps(feedback))
        legacy = [{"role": "user", "content": '{"allowed_roles":["designer"]}'}]
        feedback = json.loads(retry_messages(legacy, "outside allowed_roles")[-1]["content"])
        self.assertEqual(feedback["allowed_members"], [{"instance_id": "designer"}])

    def test_citation_retry_only_exposes_visible_sequence_numbers(self):
        prompt = [{"role": "user", "content": json.dumps({"messages": [{"seq": 3}, {"seq": 9}]})}]
        feedback = json.loads(retry_messages(prompt, "stances/1/source_seqs outside the task snapshot: [19]")[-1]["content"])
        self.assertEqual(feedback["visible_message_seqs"], [3, 9])

    async def test_response_is_scoped_to_instance_even_when_templates_match(self):
        issue = {"issue_id": "I1", "severity": "blocking", "target_item": "并发",
                 "description": "检查并发", "owner_role": FIRST, "closure_condition": "并发预约不冲突"}
        fields = {"kind": "response", "instance_id": FIRST, "issues": [issue],
                  "active_profile": {"name": "容量专家", "focus": ["并发"]}}
        snapshot = request("architect", **fields)
        with self.assertRaises(ValidationError):
            request("architect", **{**fields, "instance_id": SECOND})
        result = await RoleRunner("session", SimulationProvider(), mode="simulation").run(snapshot)
        self.assertIsNone(result.error, result.attempts)
        self.assertEqual(result.role, FIRST)
        self.assertEqual(result.output["responses"][0]["issue_id"], "I1")
        self.assertIn("并发", result.output["text"])

    async def test_real_transport_delivers_private_profile_only_as_task_data(self):
        recorded = []
        def reply(http_request):
            prompt = json.loads(http_request.content)["messages"]
            recorded.append(prompt)
            output = {"role": SECOND, "text": "核对归属", "basis": "assumption", "source_seqs": []}
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                 "message": {"content": json.dumps(output)}}]})

        snapshot = request("architect", kind="statement", instance_id=SECOND,
                           active_profile={"name": "接口专家", "custom_instructions": "核对版本兼容"})
        provider = DeepSeekProvider(api_key="offline", model="test-model", transport=httpx.MockTransport(reply))
        result = await RoleRunner("session", provider, mode="real").run(snapshot)
        self.assertIsNone(result.error, result.attempts)
        self.assertEqual(result.role, SECOND)
        system, user = recorded[0]
        self.assertNotIn("核对版本兼容", system["content"])
        self.assertEqual(json.loads(user["content"])["active_profile"]["custom_instructions"], "核对版本兼容")
        self.assertEqual(result.output["text"], "核对归属")

    async def test_system_style_changes_expression_and_keeps_decision_and_scope(self):
        async def run(style):
            snapshot = request("host", instance_id="host", active_profile={"name": "主持人", "response_style": style})
            result = await RoleRunner("session", SimulationProvider(), mode="simulation").run(snapshot)
            self.assertIsNone(result.error, result.attempts)
            return result.output

        standard, detailed = await run("standard"), await run("detailed")
        self.assertEqual(standard["target_roles"], detailed["target_roles"])
        self.assertEqual(standard["action"], detailed["action"])
        self.assertNotEqual(standard["text"], detailed["text"])

    async def test_large_simulated_team_selects_relevant_members_for_topic(self):
        candidates = ["agent_" + char * 32 for char in "abcde"]
        participants = [{"instance_id": key, "role": "architect", "name": focus, "focus": [focus]}
                        for key, focus in zip(candidates, ["缓存", "权限", "并发", "迁移", "审计"])]
        snapshot = request("host", allowed_roles=candidates, participants=participants,
                           user_input="重点是权限、并发、迁移和审计")
        result = await RoleRunner("session", SimulationProvider(), mode="simulation").run(snapshot)
        self.assertIsNone(result.error, result.attempts)
        self.assertEqual(result.output["target_roles"], candidates[1:])

    async def test_truncated_initial_draft_retries_same_task_with_compact_output_guidance(self):
        prompts = []

        class TruncatedFirst:
            async def complete(self, snapshot, messages):
                prompts.append(messages)
                if len(prompts) == 1:
                    raise ProviderError("output_truncated", usage={"completion_tokens": 4096})
                return await SimulationProvider().complete(snapshot, messages)

        snapshot = initial_request()
        result = await RoleRunner("session", TruncatedFirst(), mode="real", call_limit=2).run(snapshot)
        self.assertIsNone(result.error, result.attempts)
        self.assertEqual([attempt.error for attempt in result.attempts], ["output_truncated", None])
        self.assertEqual(prompts[0], prompts[1][:-1])
        correction = json.loads(prompts[1][-1]["content"])
        self.assertIn("全部必填视图", correction["format_instruction"])

    async def test_invalid_editorial_anchors_do_not_weaken_hard_constraint_gate(self):
        snapshot = initial_request()
        wire = await SimulationProvider().complete(snapshot, build_messages(snapshot))
        output = json.loads(wire.content)
        module = output["content"]["modules"][0]["id"]
        output["discussion_targets"] = [module, "modules", module, FIRST]
        self.assertEqual(validate_output(snapshot, json.dumps(output)).discussion_targets, (module,))
        output["discussion_targets"] = ["absent"]
        self.assertEqual(validate_output(snapshot, json.dumps(output)).discussion_targets, ())
        output["content"]["constraints"] = [{"id": "C2", "text": "冒充已确认的约束", "origin": "user",
                                             "source_seqs": [1]}]
        with self.assertRaisesRegex(ValueError, "constraints.unverified") as failure:
            validate_output(snapshot, json.dumps(output))
        correction = json.loads(retry_messages([], str(failure.exception))[-1]["content"])
        self.assertIn("initial_task.evidence.required_constraints", correction["format_instruction"])

    async def test_first_draft_repairs_only_unconfirmed_statuses_and_preserves_gate_evidence(self):
        snapshot = initial_request()
        response = await SimulationProvider().complete(snapshot, build_messages(snapshot))
        payload = json.loads(response.content)
        content = payload["content"]
        content["positioning"].update(status="confirmed", source_seqs=[])
        step = content["business_flows"][0]["steps"][0]
        step.update(status="confirmed", source_seqs=[])
        content["risks"] = [{"id": "risk-one", "text": "同一时段发生重复预约"}]
        preexisting_goal = {"source_seqs": [], **content["goals"][0]}

        class Single:
            async def complete(self, request, messages):
                return Completion(json.dumps(payload))

        result = await RoleRunner("session", Single(), mode="real", call_limit=1).run(snapshot)
        self.assertIsNone(result.error, result.attempts)
        repaired = result.output["content"]
        self.assertEqual(repaired["positioning"]["status"], "proposed")
        self.assertEqual(repaired["business_flows"][0]["steps"][0]["status"], "proposed")
        self.assertEqual(repaired["positioning"]["source_seqs"], [])
        self.assertEqual(repaired["goals"][0], preexisting_goal)
        self.assertEqual(repaired["risks"][0]["status"], "open")
        self.assertEqual({item.path for item in result.initial_draft_warnings},
                         {"/content/positioning/status", "/content/business_flows/0/steps/0/status"})
        step["source_seqs"] = [999]
        with self.assertRaisesRegex(ValueError, "evidence.invalid_reference"):
            validate_output(snapshot, json.dumps(payload))

    def test_nested_objections_and_review_findings_use_instance_ids_and_preserve_historical_owner(self):
        messages = [{"seq": 1, "role": "user", "text": "要支持场馆预订", "session_id": "session", "input_version": 1}]
        opinion = request("critic", kind="challenge", messages=messages)
        objection = {"text": "需要核对并发冲突", "source_seqs": [1], "objections": [
            {"description": "并发会重复预约吗", "owner_role": "member_1", "verification": "同时提交请求",
             "source_seqs": [1]}]}
        self.assertEqual(validate_output(opinion, json.dumps(objection)).objections[0].owner_role, FIRST)
        spec = json.loads((Path(__file__).resolve().parents[1] / "backend/fixtures/meeting-discussion-spec.json")
                          .read_text(encoding="utf-8"))
        draft = {"id": "d1", "revision": 1, "input_version": 1, "session_id": "session", "content": spec,
                 "source_map": {r["id"]: [1] for r in spec["requirements"]}}
        issue = {"issue_id": "I1", "severity": "blocking", "target_item": "FR-01", "description": "核对并发",
                 "owner_role": FIRST, "closure_condition": "重复提交只保留一条记录", "source_seqs": [1]}
        reviewer = request("reviewer", kind="review", messages=messages, draft=draft, issues=[issue])
        response = {"draft_id": "d1", "text": "需要修订", "source_seqs": [1], "verdict": "REVISE",
                    "questions": [], "new_findings": [{**issue, "issue_id": "I2", "owner_role": "接口专家"}],
                    "reassessments": [{"issue_id": "I1", "status": "open", "description": "继续核查",
                                       "source_seqs": [1], "owner_role": "member_1"}]}
        findings = validate_output(reviewer, json.dumps(response)).findings
        self.assertEqual({f.issue_id: f.owner_role for f in findings}, {"I1": FIRST, "I2": SECOND})
        response["reassessments"][0]["owner_role"] = "接口专家"
        with self.assertRaisesRegex(ValueError, "original issue owner"):
            validate_output(reviewer, json.dumps(response))
