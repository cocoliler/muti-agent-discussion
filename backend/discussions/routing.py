"""Deterministic routing for factual issues and repeated, unchanged work."""

from collections import defaultdict

from discussion_orchestration.enums import DivergenceKind, IssueStatus, MessageKind, Role
from discussion_orchestration.validation import has_new_user_evidence, issue_fingerprint, normalize_issue_text


# A capability is only a fallback hint. An eligible explicit owner wins.
CAPABILITIES = {
    Role.ARCHITECT: ("权限", "并发", "一致性", "接口", "事务", "安全", "concurrency", "authorization"),
    Role.DESIGNER: ("交互", "键盘", "界面", "空状态", "反馈", "无障碍", "accessibility", "keyboard"),
    Role.PRODUCT: ("首版范围", "优先级", "业务流程", "scope", "priority"),
    Role.RESEARCH: ("访谈", "用户样本", "样本量", "interview", "sample"),
    Role.BUSINESS: ("市场", "竞品", "定价", "pricing", "market"),
}


def _capabilities(role, session):
    member = session.member_profile(role) if session else None
    tags = CAPABILITIES.get(role, ())
    if member is None:
        return tags
    # 内置角色继续使用已有路由词；项目专家以自己的能力标签参与匹配。
    return set(tags).union(tag.casefold() for tag in member.get("capabilities", ()))


def directed_role(eligible, text, issue=None, reference=None, *, session=None):
    if issue and issue.assignee in eligible:
        return issue.assignee
    if reference and reference.role in eligible:
        return reference.role
    context = f"{text} {issue.summary if issue else ''}".casefold()
    return max(eligible, key=lambda role: (
        sum(tag in context for tag in _capabilities(role, session)),
        (session.template_role(role) if session else role) == Role.PRODUCT, role.value,
    ))


def fact_routes(issues, scope, messages, *, active, session=None):
    sources = {message.seq: message.role for message in messages}
    custom = bool(session and session.team_snapshot and session.team_snapshot.get("team_id") != "default")
    assignments = defaultdict(list)
    comparison = []
    for issue in issues:
        if issue.kind != DivergenceKind.FACT:
            continue
        cited = next((sources.get(seq) for seq in reversed(issue.source_seqs)
                      if sources.get(seq) in scope), None)
        owner = issue.assignee if issue.assignee in scope else None
        text = f"{issue.summary} {issue.closure_condition or ''}".casefold()
        scores = {role: sum(tag in text for tag in _capabilities(role, session)) for role in scope}
        best = max(scores.values(), default=0)
        matches = [role for role in scope if scores[role] == best and best]
        if custom and not (owner or cited or matches):
            comparison.append({"issue_id": issue.issue_id, "baseline": None, "suggested": None,
                               "selected": None, "reason": "capability_gap", "applied_reason": "capability_gap"})
            continue
        baseline = owner or cited or scope[0]
        inferred = matches[0] if len(matches) == 1 else None
        if custom and len(matches) > 1:
            # 同分优先选已给出依据的成员，其次按议题名单顺序选择。
            inferred = cited if cited in matches else matches[0]
        suggested = owner or inferred or baseline
        selected = suggested if active else baseline
        baseline_reason = "existing_owner" if owner else "source_author" if cited else "topic_scope"
        reason = "capability_match" if inferred and not owner else baseline_reason
        if custom and inferred and len(matches) > 1 and not owner:
            reason = "capability_tie_source" if inferred == cited else "capability_tie_order"
        applied_reason = reason if active else baseline_reason
        assignments[selected.value].append(issue.issue_id)
        comparison.append({
            "issue_id": issue.issue_id, "baseline": baseline.value, "suggested": suggested.value,
            "selected": selected.value, "reason": reason, "applied_reason": applied_reason,
        })
    return dict(assignments), comparison


def fact_proposal(issues, scope, session, mode):
    assignments, routes = fact_routes(issues, scope, session.messages, session=session, active=mode == "active")
    gaps = {r["issue_id"] for r in routes if r["reason"] == "capability_gap"}
    if gaps:
        pending = [issue for issue in issues if issue.issue_id in gaps]
        return {"action": "ask_user", "issue_ids": [i.issue_id for i in pending],
                "questions": [f"当前团队缺少核对「{i.summary}」的依据或专长。请补充能验证"
                              f"「{i.closure_condition or i.summary}」的业务事实或参考材料。" for i in pending],
                "routing": {"mode": mode, "comparison": [r for r in routes if r["issue_id"] in gaps]}}
    explanations = {"existing_owner": "已有负责角色", "capability_match": "能力匹配",
                    "source_author": "熟悉现有依据", "topic_scope": "议题范围内的默认角色",
                    "capability_tie_source": "能力同分，优先采用已有依据的作者",
                    "capability_tie_order": "能力同分，按议题名单顺序选择"}
    reason = "点名回应：" + "；".join(
        f"{r['issue_id']} 由 {session.member_name(r['selected'])} 核对（{explanations[r['applied_reason']]}）"
        for r in routes
    )
    return {"action": "name_responses", "assignments": assignments, "reason": reason,
            "routing": {"mode": mode, "comparison": routes}}


def _response_signature(response):
    return (normalize_issue_text(response.treatment), normalize_issue_text(response.verification))


def stalled_facts(session, issues):
    """Two matching completed responses without a changed treatment or independent new evidence."""
    messages = {message.seq: message for message in session.messages}
    history = defaultdict(lambda: defaultdict(list))
    for issue in session.issues.values():
        message = messages.get(issue.response_seq)
        if (issue.input_version == session.input_version and issue.kind == DivergenceKind.FACT
                and issue.status in (IssueStatus.ANSWERED, IssueStatus.CLOSED) and issue.response
                and message and message.kind == MessageKind.RESPONSE and message.input_version == session.input_version):
            history[issue_fingerprint(issue)][message.seq].append(issue)
    stalled = []
    for issue in issues:
        if issue.kind != DivergenceKind.FACT or issue.needs_user:
            continue
        previous = history.get(issue_fingerprint(issue), {})
        sequences = sorted(previous)[-2:]
        if len(sequences) < 2:
            continue
        first, latest = (previous[seq] for seq in sequences)
        if len({_response_signature(item.response) for item in (*first, *latest)}) != 1:
            continue
        earlier_sources = {seq for item in first for seq in (*item.source_seqs, *item.response.source_seqs)}
        later_sources = {seq for item in latest for seq in (*item.source_seqs, *item.response.source_seqs)} | set(issue.source_seqs)
        if has_new_user_evidence(messages, later_sources - earlier_sources, sequences[0]):
            continue
        stalled.append(issue)
    return stalled
