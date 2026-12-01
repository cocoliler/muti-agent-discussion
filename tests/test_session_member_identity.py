import json
from dataclasses import replace
import unittest

from backend.discussions.codec import decode, dumps, load_session, loads
from backend.discussions.directed import enqueue, role_choices
from backend.discussions.errors import ApiError
from backend.discussions.routing import fact_proposal, fact_routes
from backend.discussions.schemas import UserInteraction
from discussion_orchestration import (
    Agenda, AgendaItem, DiscussionEngine, DiscussionSession, DraftRevision, HostProposal, Issue, MessageKind, ReasonCode,
    ReviewFinding, ReviewResult, Role, SessionStatus, Severity, SpeakerOutput, TaskKind, Verdict, WaitingFor,
)
from discussion_orchestration.models import OptionStance
from tests.test_engine_scoring import scorecard, tradeoff_issue


class SessionMemberIdentityTest(unittest.TestCase):
    def setUp(self):
        self.engine = DiscussionEngine()
        self.a = "agent_" + "a" * 32
        self.b = "agent_" + "b" * 32
        self.team = {"members": [
            {"instance_id": "host", "role": "host", "name": "主持"},
            {"instance_id": self.a, "role": "architect", "name": "数据工程", "capabilities": ["索引"]},
            {"instance_id": self.b, "role": "architect", "name": "身份管理", "capabilities": ["身份"]},
        ]}
        self.session = self.engine.create_session(session_id="custom", project_id="p", idea="建审批系统",
                                                 team_snapshot=self.team)

    def request(self, kind, **kwargs):
        return UserInteraction(interaction_type=kind, content="身份校验谁来审核？",
                               expected_input_version=1, expected_state_version=1, **kwargs)

    def test_frozen_roster_dispatch_and_storage_keep_distinct_instances(self):
        self.team["members"].clear()
        decision = self.engine.submit_agenda(self.session, Agenda("设计", (AgendaItem("t", "权限", "如何校验？"),)))
        self.assertTrue(decision.ok, decision.message)
        self.assertEqual({task.role.value for task in decision.tasks}, {self.a, self.b})
        self.assertIsNone(self.session.resolve_member("architect", by_template=True))
        restored = loads(dumps(self.session), DiscussionSession)
        self.assertEqual(restored.template_role(Role(self.a)), Role.ARCHITECT)
        self.assertEqual(restored.review_roles(), (Role(self.a), Role(self.b)))
        self.assertEqual({t.role for t in restored.tasks.values()}, {Role(self.a), Role(self.b)})
        self.assertEqual([p["name"] for p in role_choices(restored, [], [], True)], ["数据工程", "身份管理"])

    def test_invalid_roster_target_and_ambiguity_rejected_before_dispatch(self):
        foreign = Role("agent_" + "c" * 32)
        decision = self.engine.submit_agenda(self.session, Agenda("设计", (
            AgendaItem("t", "权限", "如何校验？", (foreign,), (foreign,)),)))
        self.assertFalse(decision.ok)
        for target in ("architect", "host", foreign.value):
            with self.assertRaises(ApiError):
                enqueue(self.engine, self.session, self.request("ask_agent", target_role=target), "invalid", [])
        self.assertFalse(self.session.directed_tasks)
        self.assertEqual(len(self.session.messages), 1)

    def test_routing_and_second_opinion_use_individual_specialists(self):
        issue = Issue("i", "t", Role.CHALLENGER, "身份校验", Severity.MAJOR)
        routes, _ = fact_routes([issue], self.session.specialist_roles(), [], active=True, session=self.session)
        self.assertEqual(routes, {self.b: ["i"]})
        source = self.engine._append(self.session, Role(self.b), MessageKind.STATEMENT, "身份建议")
        result = enqueue(self.engine, self.session, self.request("request_second_opinion", target_message_seq=source.seq),
                         "second", [])
        self.assertEqual(result.tasks[0].role, Role(self.a))
        with self.assertRaises(ApiError):
            enqueue(self.engine, self.session, self.request("request_second_opinion", target_message_seq=source.seq,
                                                           target_role=self.b), "self", [])
        owner, _ = fact_routes([replace(issue, assignee=Role(self.a))], self.session.specialist_roles(), [],
                               active=True, session=self.session)
        self.assertEqual(owner, {self.a: ["i"]})

    def test_old_snapshots_still_decode_and_foreign_ids_cannot_join(self):
        original = self.engine.create_session(session_id="old", project_id="p", idea="旧讨论")
        data = json.loads(dumps(original))
        del data["data"]["team_snapshot"]
        restored = loads(json.dumps(data), DiscussionSession)
        self.assertIsNone(restored.team_snapshot)
        self.assertEqual(restored.resolve_member("research"), Role.RESEARCH)
        self.assertIsNone(restored.resolve_member(self.a))
        legacy = enqueue(self.engine, restored, self.request("ask_agent", target_role="research"), "legacy", [])
        self.assertEqual(legacy.tasks[0].role, Role.RESEARCH)
        with self.assertRaises(ValueError):
            Role("agent_reviewer")

    def test_exact_target_distinguishes_builtin_and_copy_and_unique_legacy_role(self):
        self.team["members"][1] = {"instance_id": "architect", "role": "architect", "name": "技术架构师"}
        session = self.engine.create_session(session_id="mixed", project_id="p", idea="设计", team_snapshot=self.team)
        with self.assertRaises(ApiError):
            enqueue(self.engine, session, self.request("ask_agent", target_role="architect"), "ambiguous", [])
        for identifier in ("architect", self.b):
            result = enqueue(self.engine, session, self.request("ask_agent", target_agent_id=identifier), identifier, [])
            self.assertEqual(result.tasks[0].role, Role(identifier))
        self.team["members"].pop(1)
        solo = self.engine.create_session(session_id="solo", project_id="p", idea="设计", team_snapshot=self.team)
        result = enqueue(self.engine, solo, self.request("ask_agent", target_role="architect"), "legacy", [])
        self.assertEqual(result.tasks[0].role, Role(self.b))
        reference = self.engine._append(solo, Role(self.b), MessageKind.STATEMENT, "观点")
        with self.assertRaises(ApiError):
            enqueue(self.engine, solo, self.request("request_second_opinion", target_message_seq=reference.seq), "alone", [])

    def test_same_template_review_assigns_only_the_named_instance(self):
        self.engine.submit_agenda(self.session, Agenda("设计", (AgendaItem("t", "权限", "如何校验？"),)))
        self.session.tasks.clear()
        self.session.status = SessionStatus.REVIEWING
        self.session.waiting_for = WaitingFor.REVIEW
        self.session.drafts.append(DraftRevision("v1", 1, 1, {}))
        finding = ReviewFinding("f", Severity.MAJOR, "scope", "缺少身份校验", "补充校验步骤", Role(self.b))
        review = ReviewResult("r", self.session.session_id, "v1", 1, Verdict.REVISE, (finding,))
        ambiguous = replace(review, findings=(replace(finding, responsible_role=Role.ARCHITECT),))
        self.assertEqual(self.engine.submit_review(self.session, ambiguous).code,
                         ReasonCode.REVISE_WITHOUT_RESPONSIBLE_ROLE)
        self.assertTrue(self.engine.submit_review(self.session, review).ok)
        decision = self.engine.require_changes(self.session, "")
        self.assertTrue(decision.ok, decision.message)
        self.assertEqual([t.role for t in decision.tasks], [Role(self.b)])
        self.assertEqual(self.session.issues["f"].assignee, Role(self.b))

    def test_unowned_fact_without_capability_pauses_for_evidence_with_audited_gap(self):
        for mode in ("active", "shadow"):
            with self.subTest(mode=mode):
                session = self.engine.create_session(session_id=mode, project_id="p", idea="设计", team_snapshot=self.team)
                self.engine.submit_agenda(session, Agenda("设计", (AgendaItem("t", "事实", "如何验收？"),)))
                session.tasks.clear()
                session.waiting_for = WaitingFor.HOST_DECISION
                gap = Issue("missing", "t", Role.CHALLENGER, "员工餐费报销额度", Severity.BLOCKING,
                            closure_condition="确认生效的本年度标准", source_seqs=(1,))
                session.issues[gap.issue_id] = gap
                proposal = fact_proposal([gap], session.specialist_roles(), session, mode)
                self.assertEqual(proposal["action"], "ask_user")
                self.assertEqual(proposal["routing"]["comparison"][0]["applied_reason"], "capability_gap")
                self.assertTrue(self.engine.propose(session, decode(HostProposal, proposal)).ok)
                self.assertEqual(session.status, SessionStatus.CLARIFYING)
                self.assertEqual(session.messages[-1].issue_ids, (gap.issue_id,))
                self.assertIn(gap.closure_condition, session.messages[-1].text)
                self.assertTrue(gap.needs_user)
                self.assertEqual(gap.status.value, "open")

    def test_same_expert_handles_different_topics_in_separate_revision_tasks(self):
        owner, peer = Role(self.a), Role(self.b)
        self.engine.submit_agenda(self.session, Agenda("设计", (
            AgendaItem("T1", "身份", "谁能访问？", (owner,), (owner,), draft_refs=("FR-01",)),
            AgendaItem("T2", "事务", "如何保存？", (owner,), (owner, peer), draft_refs=("FR-02",)),
        )))
        self.session.topic_id = "T2"
        self.session.tasks.clear()
        self.session.status = SessionStatus.REVIEWING
        self.session.waiting_for = WaitingFor.REVIEW
        self.session.drafts.append(DraftRevision("v1", 1, 1, {}))
        findings = tuple(ReviewFinding(key, Severity.MAJOR, target, "缺乏可观察结果", "补充条件", owner)
                         for key, target in (("f1", "FR-01"), ("f2", "FR-02")))
        review = ReviewResult("r", self.session.session_id, "v1", 1, Verdict.REVISE, findings)
        self.assertTrue(self.engine.submit_review(self.session, review).ok)
        decision = self.engine.require_changes(self.session, "")
        self.assertEqual({(task.role, task.topic_id, task.issue_ids) for task in decision.tasks},
                         {(owner, "T1", ("f1",)), (owner, "T2", ("f2",))})
        # 恢复旧版错误绑定的在途任务，保留原任务 ID 和已发生的失败次数。
        first = next(task for task in decision.tasks if task.topic_id == "T1")
        self.session.tasks[first.task_id] = replace(first, topic_id="T2")
        self.session.failures[first.task_id] = ["previous_attempt"]
        restored = load_session(dumps(self.session))
        self.assertEqual(restored.tasks[first.task_id], first)
        self.assertEqual(restored.failures[first.task_id], ["previous_attempt"])

    def test_equal_capabilities_choose_a_matching_expert_with_a_stable_reason(self):
        self.team["members"].append({"instance_id": "designer", "role": "designer", "name": "交互", "capabilities": ["身份"]})
        session = self.engine.create_session(session_id="tie", project_id="p", idea="设计", team_snapshot=self.team)
        issue = Issue("i", "t", Role.CHALLENGER, "身份验证", Severity.MAJOR, source_seqs=(1,))
        proposal = fact_proposal([issue], session.specialist_roles(), session, "active")
        self.assertEqual(proposal["assignments"], {self.b: ["i"]})
        self.assertEqual(proposal["routing"]["comparison"][0]["applied_reason"], "capability_tie_order")
        cited = self.engine._append(session, Role.DESIGNER, MessageKind.STATEMENT, "身份依据")
        proposal = fact_proposal([replace(issue, source_seqs=(cited.seq,))], session.specialist_roles(), session, "active")
        self.assertEqual(proposal["assignments"], {"designer": ["i"]})
        self.assertEqual(proposal["routing"]["comparison"][0]["applied_reason"], "capability_tie_source")

    def test_scoring_preserves_two_separate_stances_on_reload(self):
        self.engine.submit_agenda(self.session, Agenda("设计", (AgendaItem("t", "权限", "如何校验？"),)))
        self.session.tasks.clear()
        self.session.waiting_for = WaitingFor.HOST_DECISION
        self.session.covered_statements = {"t": set(self.session.specialist_roles())}
        self.session.challenged_topics = {"t"}
        self.session.issues["I-T"] = tradeoff_issue(self.session)
        task = self.engine.submit_candidate_draft(self.session).tasks[0]
        submission = SpeakerOutput(
            task_id=task.task_id, session_id=self.session.session_id, role=Role.HOST, kind=TaskKind.SCORING,
            input_version=1, snapshot_ref=self.session.snapshot_ref, round_no=task.round_no,
            topic_id=task.topic_id, text="比较两种方案", source_seqs=(1,), scorecard=scorecard(),
        )
        decision = self.engine.submit_output(self.session, submission)
        self.assertEqual({t.role for t in decision.tasks}, {Role(self.a), Role(self.b)})
        for task in decision.tasks:
            stance = replace(submission, task_id=task.task_id, role=task.role, kind=TaskKind.STANCE, scorecard=None,
                             stances=tuple(OptionStance(o.option_id, "conditional", "需要业务验证", (1,))
                                           for o in submission.scorecard.options))
            self.assertTrue(self.engine.submit_output(self.session, stance).ok)
        restored = loads(dumps(self.session), DiscussionSession)
        self.assertEqual(set(restored.scorecards[0].stances), {Role(self.a), Role(self.b)})
