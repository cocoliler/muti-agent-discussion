"""Versioned project profiles and team rosters. Every saved version is immutable."""
import json
from typing import Annotated, Literal
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .errors import ApiError

Specialty = Literal["product", "architect", "designer"]
SystemRole = Literal["host", "challenger", "reviewer"]
Style = Literal["standard", "concise", "detailed"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Tags = Annotated[list[Tag], Field(max_length=12)]


class CatalogInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProfileInput(CatalogInput):
    role: Specialty
    name: Name
    description: str = Field(default="", max_length=500)
    goal: str = Field(default="", max_length=500)
    capabilities: Tags = Field(default_factory=list)
    focus: Tags = Field(default_factory=list)
    boundaries: Tags = Field(default_factory=list)
    custom_instructions: str = Field(default="", max_length=1200)
    response_style: Style = "standard"
    enabled: bool = Field(default=True, strict=True)


class ProfileUpdate(ProfileInput):
    expected_revision: int = Field(ge=1, strict=True)


class MemberRef(CatalogInput):
    definition_id: str = Field(min_length=1, max_length=60)
    profile_revision: int = Field(ge=1, strict=True)


class TeamInput(CatalogInput):
    team_id: UUID | None = None
    expected_revision: int | None = Field(default=None, ge=0, strict=True)
    name: Name
    members: list[MemberRef] = Field(min_length=1, max_length=12)
    system_styles: dict[SystemRole, Style] = Field(default_factory=dict)


BUILTINS = {
    "product": ("产品经理", "梳理用户价值、需求范围和业务优先级", ["业务价值", "范围", "优先级"]),
    "architect": ("技术架构师", "明确接口、数据一致性、权限和失败处理", ["架构", "权限", "并发"]),
    "designer": ("用户体验设计师", "验证用户目标、交互流程和可访问性", ["交互", "体验", "可访问性"]),
}
SYSTEM = {
    "host": ("主持人", "推动议程、整合意见并起草需求规格"),
    "challenger": ("质疑者", "检查证据、矛盾与待验证的假设"),
    "reviewer": ("独立评审", "独立复核冻结稿及问题整改"),
}


def builtin(key):
    name, description, tags = BUILTINS[key]
    return dict(ProfileInput(role=key, name=name, description=description, capabilities=tags).model_dump(),
                definition_id=key, revision=1)


def profile_history(conn, project, identity):
    if identity in BUILTINS:
        return [builtin(identity)]
    rows = conn.execute("SELECT profile FROM agent_profile_revisions WHERE project_id=? AND definition_id=? "
                        "ORDER BY revision DESC", (project, identity))
    history = [json.loads(row[0]) for row in rows]
    if not history:
        raise ApiError("NOT_FOUND", "当前项目没有该角色")
    return history


def _profile(conn, project, identity, revision=None):
    if identity in BUILTINS:
        if revision in (None, 1):
            return builtin(identity)
    else:
        row = conn.execute("SELECT profile FROM agent_profile_revisions WHERE project_id=? AND definition_id=? "
                           "AND (? IS NULL OR revision=?) ORDER BY revision DESC LIMIT 1",
                           (project, identity, revision, revision)).fetchone()
        if row:
            return json.loads(row[0])
    raise ApiError("NOT_FOUND", "当前项目没有该角色或修订")


def list_profiles(conn, project):
    rows = conn.execute("SELECT profile FROM agent_profile_revisions AS p WHERE project_id=? AND NOT EXISTS "
                        "(SELECT 1 FROM agent_profile_revisions AS n WHERE n.project_id=p.project_id "
                        "AND n.definition_id=p.definition_id AND n.revision>p.revision) ORDER BY definition_id",
                        (project,))
    return [builtin(key) for key in BUILTINS] + [json.loads(row[0]) for row in rows]


def save_profile(conn, project, body, identity=None):
    revision = 1
    if identity is not None:
        if identity in BUILTINS:
            raise ApiError("VALIDATION_FAILED", "内置模板只读，可先复制为项目角色")
        previous = _profile(conn, project, identity)
        if previous["revision"] != body.expected_revision:
            raise ApiError("REVISION_CONFLICT", "角色已被其他人修改，请刷新后再保存")
        if previous["role"] != body.role:
            raise ApiError("VALIDATION_FAILED", "修改基础职责请新建角色")
        revision = previous["revision"] + 1
    else:
        identity = str(uuid4())
    profile = dict(body.model_dump(exclude={"expected_revision"}), definition_id=identity, revision=revision)
    conn.execute("INSERT INTO agent_profile_revisions(project_id,definition_id,revision,profile) VALUES (?,?,?,?)",
                 (project, identity, revision, json.dumps(profile, ensure_ascii=False)))
    return profile


def _snapshot(team, revision_id, revision, name, profiles, styles):
    members = []
    for profile in profiles:
        identity = profile["definition_id"]
        instance = identity if identity in BUILTINS else "agent_" + uuid5(UUID(team), identity).hex
        members.append(dict(profile, instance_id=instance, profile_revision=profile["revision"]))
    for role, (title, description) in SYSTEM.items():
        members.append(dict(instance_id=role, role=role, definition_id=role, profile_revision=1,
                            name=title, description=description, response_style=styles.get(role, "standard")))
    return dict(team_id=team, team_revision_id=revision_id, revision=revision, name=name, members=members,
                system_styles=styles)


def default_team():
    return _snapshot("default", "default-v1", 1, "默认团队", [builtin(key) for key in BUILTINS], {})


def assert_enabled(conn, project, snapshot):
    for member in snapshot["members"]:
        identity = member["definition_id"]
        if identity not in BUILTINS and identity not in SYSTEM and not _profile(conn, project, identity)["enabled"]:
            raise ApiError("VALIDATION_FAILED", f"成员「{member['name']}」已停用，请保存新的团队版本")


def save_team(conn, project, body):
    team = str(body.team_id or uuid4())
    revision = 1
    if body.team_id:
        row = conn.execute("SELECT MAX(revision) FROM agent_team_revisions WHERE project_id=? AND team_id=?",
                           (project, team)).fetchone()
        if row[0] is None:
            raise ApiError("NOT_FOUND", "当前项目没有该团队")
        if body.expected_revision != row[0]:
            raise ApiError("REVISION_CONFLICT", "团队已更新，请刷新后再保存")
        revision = row[0] + 1
    elif body.expected_revision not in (None, 0):
        raise ApiError("VALIDATION_FAILED", "新建团队的期望版本应为 0")
    if len({ref.definition_id for ref in body.members}) != len(body.members):
        raise ApiError("VALIDATION_FAILED", "同一角色定义在团队中只能使用一次；可复制为另一名专家")
    profiles = [_profile(conn, project, ref.definition_id, ref.profile_revision) for ref in body.members]
    if any(not profile["enabled"] for profile in profiles):
        raise ApiError("VALIDATION_FAILED", "选中的角色修订已停用")
    version = str(uuid4())
    snapshot = _snapshot(team, version, revision, body.name, profiles, body.system_styles)
    assert_enabled(conn, project, snapshot)
    conn.execute("INSERT INTO agent_team_revisions(project_id,team_id,revision,team_revision_id,snapshot) "
                 "VALUES (?,?,?,?,?)",
                 (project, team, revision, version, json.dumps(snapshot, ensure_ascii=False)))
    return snapshot


def list_teams(conn, project):
    rows = conn.execute("SELECT snapshot FROM agent_team_revisions AS t WHERE project_id=? AND NOT EXISTS "
                        "(SELECT 1 FROM agent_team_revisions AS n WHERE n.project_id=t.project_id "
                        "AND n.team_id=t.team_id AND n.revision>t.revision) ORDER BY team_id", (project,))
    return [json.loads(row[0]) for row in rows]


def load_team(conn, project, version):
    if version == "default-v1":
        return default_team()
    row = conn.execute("SELECT snapshot FROM agent_team_revisions WHERE project_id=? AND team_revision_id=?",
                       (project, version)).fetchone()
    if row is None:
        raise ApiError("NOT_FOUND", "当前项目没有这个团队版本")
    return json.loads(row[0])
