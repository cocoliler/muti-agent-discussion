"""Two experts with the same template retain independent task and retry histories through signoff."""
import asyncio
import json
import os
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.discussions.routes import build_service, install
from backend.discussions.agent_execution import AgentExecution
from backend.roles.contracts import SPEC_VALIDATOR
from backend.roles.provider import Completion, ProviderError
from backend.roles.simulation import SimulationProvider
from tests.test_host_working_draft import IDEA


class TeamDiscussionFlowTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DISCUSSION_AGENT_MODE": "simulation", "DISCUSSION_INITIAL_DRAFT_MODE": "draft_first",
            "DISCUSSION_INITIAL_CONSTRAINTS": "[]",
        }))
        directory = self.enterContext(TemporaryDirectory())
        app = FastAPI()
        install(app, build_service(Path(directory) / "team.db"), with_agents=True, with_export=True)
        self.client = self.enterContext(TestClient(app))

    def post(self, path, body):
        response = self.client.post(path, json=body, headers={"Idempotency-Key": str(uuid4())})
        response.raise_for_status()
        data = response.json()
        if "decision" in data:
            self.assertTrue(data["decision"]["ok"], data["decision"])
        return data

    def test_host_can_select_four_of_five_same_template_members_across_batches(self):
        project = f"/api/v1/projects/{uuid4()}"
        refs = []
        for name in ("身份", "事务", "搜索", "备份", "网络"):
            profile = self.post(project + "/agent-profiles", {"role": "architect", "name": name, "capabilities": [name]})
            refs.append({"definition_id": profile["definition_id"], "profile_revision": profile["revision"]})
        team = self.post(project + "/teams", {"name": "架构组", "members": refs})
        specialists = [m["instance_id"] for m in team["members"] if m["role"] == "architect"]
        selected = specialists[1:]
        running = 0
        high_water = 0
        calls = Counter()
        original = SimulationProvider.complete

        async def selected_agenda(provider, request, messages):
            nonlocal running, high_water
            if request.kind == "statement" and not request.focus:
                calls[request.instance_id] += 1
                running += 1
                high_water = max(high_water, running)
                try:
                    await asyncio.sleep(0)
                    return await original(provider, request, messages)
                finally:
                    running -= 1
            completed = await original(provider, request, messages)
            if request.kind == "initial_outline":
                payload = json.loads(completed.content)
                payload["target_roles"] = selected
                return Completion(json.dumps(payload), completed.usage)
            return completed

        with patch.object(SimulationProvider, "complete", selected_agenda):
            created = self.post(project + "/discussions", {"team_revision_id": team["team_revision_id"], "idea": IDEA})
        state = self.client.get(f"/api/v1/discussions/{created['id']}").json()
        self.assertEqual(state["status"], "awaiting_confirmation")
        self.assertEqual(calls, {member: 1 for member in selected})
        self.assertEqual(high_water, 3)

    def test_targeted_retry_does_not_repeat_colleague_and_signed_spec_downloads(self):
        project = f"/api/v1/projects/{uuid4()}"
        refs = []
        for name in ("身份权限专家", "事务一致性专家"):
            profile = self.post(project + "/agent-profiles", {"role": "architect", "name": name, "capabilities": [name]})
            refs.append({"definition_id": profile["definition_id"], "profile_revision": profile["revision"]})
        team = self.post(project + "/teams", {"name": "技术复核组", "members": refs})
        first, second = [m["instance_id"] for m in team["members"] if m["role"] == "architect"]
        created = self.post(project + "/discussions", {"team_revision_id": team["team_revision_id"], "idea": IDEA})
        path = f"/api/v1/discussions/{created['id']}"
        state = self.client.get(path).json()
        self.assertEqual(state["status"], "awaiting_confirmation")
        original = SimulationProvider.complete
        calls = Counter()

        async def fail_second_once(provider, request, messages):
            if request.directed:
                calls[request.instance_id] += 1
                if request.instance_id == second and calls[second] == 1:
                    raise ProviderError("fixture_unavailable")
            return await original(provider, request, messages)

        with patch.object(SimulationProvider, "complete", fail_second_once):
            for target in (first, second):
                self.post(path + "/interactions", {"interaction_type": "ask_agent", "target_agent_id": target,
                          "content": "请说明负责范围内的验收条件。", "expected_input_version": state["input_version"],
                          "expected_state_version": state["state_version"]})
                state = self.client.get(path).json()
            good, failed = state["directed_tasks"]
            self.assertEqual((good["target_role"], good["execution_status"]), (first, "COMPLETED"))
            self.assertEqual((failed["target_role"], failed["execution_status"], failed["error_code"]),
                             (second, "FAILED", "fixture_unavailable"))
            self.post(path + "/actions", {"type": "retry_directed", "expected_state_version": state["state_version"],
                      "payload": {"interaction_id": failed["interaction_id"], "expected_input_version": state["input_version"]}})
            state = self.client.get(path).json()

        good_after, recovered = state["directed_tasks"]
        self.assertEqual(calls, {first: 1, second: 2})
        self.assertEqual(good_after, good)
        self.assertEqual((recovered["task_id"], recovered["execution_status"]), (failed["task_id"], "COMPLETED"))
        messages = self.client.get(path + "/messages").json()["items"]
        authors = {m["seq"]: m["role"] for m in messages}
        self.assertEqual([authors[t["result_message_seq"]] for t in (good_after, recovered)], [first, second])
        for _ in range(10):
            draft = state["active_draft"]
            if draft["review_verdict"] != "revise":
                break
            self.post(path + "/actions", {"type": "require_changes", "expected_state_version": state["state_version"],
                                         "payload": {"draft_id": draft["draft_id"]}})
            state = self.client.get(path).json()
        self.assertEqual(state["active_draft"]["review_verdict"], "pass")
        self.post(path + "/confirm", {"draft_id": state["active_draft"]["draft_id"], "input_version": state["input_version"],
                                     "expected_state_version": state["state_version"]})
        signed = self.client.get(path).json()
        self.assertEqual(signed["status"], "completed")
        downloaded = self.client.get(signed["export_url"])
        downloaded.raise_for_status()
        self.assertIn("attachment", downloaded.headers["content-disposition"])
        SPEC_VALIDATOR.validate(downloaded.json())

    def test_cross_topic_review_reaches_both_scoped_experts_and_re_review(self):
        project = f"/api/v1/projects/{uuid4()}"
        refs = []
        for name in ("权限专家", "事务专家"):
            profile = self.post(project + "/agent-profiles", {"role": "architect", "name": name})
            refs.append({"definition_id": profile["definition_id"], "profile_revision": profile["revision"]})
        team = self.post(project + "/teams", {"name": "分议题评审", "members": refs})
        first, last = [m["instance_id"] for m in team["members"] if m["role"] == "architect"]
        # 初始议程走已有的手工提交入口，后续所有步骤由实际工作者执行。
        with patch.object(AgentExecution, "run", new_callable=AsyncMock):
            created = self.post(project + "/discussions", {"team_revision_id": team["team_revision_id"], "idea": IDEA})
        path = f"/api/v1/discussions/{created['id']}"
        original = SimulationProvider.complete
        reviews, responses = [], []

        async def request_two_fixes(provider, request, messages):
            result = await original(provider, request, messages)
            if request.kind == "response":
                responses.append(request)
            if request.kind == "review":
                reviews.append(request)
                if len(reviews) == 1:
                    output = json.loads(result.content)
                    requirement = request.draft.content["requirements"][0]["id"]
                    findings = [{
                        "issue_id": code, "severity": "blocking", "target_item": requirement,
                        "description": change, "owner_role": owner,
                        "closure_condition": change, "source_seqs": request.draft.source_map[requirement],
                        "status": "open",
                    } for code, change, owner in (
                        ("fix-a", "用户尝试查询他人预约时显示拒绝结果。", first),
                        ("fix-b", "用户重复提交同一预约时显示已存在的预约编号。", last),
                    )]
                    output.update(verdict="REVISE", questions=[], findings=findings)
                    return Completion(json.dumps(output), result.usage)
            return result

        with patch.object(SimulationProvider, "complete", request_two_fixes):
            self.post(path + "/actions", {"type": "submit_agenda", "expected_state_version": created["state_version"],
                      "payload": {"summary": "预约权限和并发", "items": [
                          {"topic_id": t, "title": title, "question": title, "required_roles": [member], "role_scope": [member]}
                          for t, title, member in (("T1", "谁可查看预约？", first), ("T2", "怎样避免重复预约？", last))
                      ]}})
            state = self.client.get(path).json()
            self.assertEqual(state["status"], "awaiting_confirmation")
            self.assertEqual(state["active_draft"]["review_verdict"], "revise")
            self.post(path + "/actions", {"type": "require_changes", "expected_state_version": state["state_version"],
                                         "payload": {"draft_id": state["active_draft"]["draft_id"]}})
        state = self.client.get(path).json()
        self.assertEqual(state["status"], "awaiting_confirmation")
        self.assertGreaterEqual(len(reviews), 2)
        corrected = {r.instance_id: (r.topic_id, r.allowed_roles, r.issues[0].issue_id)
                     for r in responses if r.issues[0].issue_id in {"fix-a", "fix-b"}}
        self.assertEqual(corrected, {first: ("T1", [first], "fix-a"), last: ("T2", [last], "fix-b")})
        evidence = {i.issue_id: i for i in reviews[-1].issues}
        for code, member in (("fix-a", first), ("fix-b", last)):
            self.assertEqual(evidence[code].owner_role, member)
            self.assertTrue(evidence[code].treatment)
            self.assertTrue(evidence[code].source_seqs)
        verified = {f["issue_id"] for f in state["reviews"][-1]["verified_findings"]}
        self.assertTrue({"fix-a", "fix-b"} <= verified, verified)
