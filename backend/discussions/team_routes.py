"""Project-scoped HTTP endpoints for Agent profiles and team revisions."""
import json
from uuid import UUID

from fastapi import Header

from . import team_catalog as catalog
from .errors import ApiError
from .repository import utcnow
from .team_catalog import ProfileInput, ProfileUpdate, TeamInput


def install_team_routes(router, service_dep, require_key, canonical_hash):
    profiles = "/projects/{project_id}/agent-profiles"
    teams = "/projects/{project_id}/teams"
    key_header = Header(default=None, alias="Idempotency-Key")

    def write(service, scope, key, body, status, callback):
        key = require_key(key)
        digest = canonical_hash(body)
        with service.repo.write_transaction() as conn:
            prior = conn.execute("SELECT request_hash,response_body FROM idempotency_keys WHERE scope=? AND key=?",
                                 (scope, key)).fetchone()
            if prior:
                if prior["request_hash"] != digest:
                    raise ApiError("IDEMPOTENCY_CONFLICT", "幂等键已用于另一个请求")
                return json.loads(prior["response_body"])
            result = callback(conn)
            conn.execute("INSERT INTO idempotency_keys(scope,key,request_hash,status_code,response_body,created_at) "
                         "VALUES(?,?,?,?,?,?)", (scope, key, digest, status, json.dumps(result, ensure_ascii=False),
                                                utcnow()))
        return result

    @router.get(profiles)
    def list_agent_profiles(project_id: UUID, service=service_dep):
        with service.repo.connect() as conn:
            return {"items": catalog.list_profiles(conn, str(project_id))}

    @router.get(profiles + "/{definition_id}/revisions")
    def list_profile_revisions(project_id: UUID, definition_id: str, service=service_dep):
        with service.repo.connect() as conn:
            return {"items": catalog.profile_history(conn, str(project_id), definition_id)}

    @router.post(profiles, status_code=201)
    def create_agent_profile(project_id: UUID, body: ProfileInput, service=service_dep, key: str | None = key_header):
        return write(service, f"POST /projects/{project_id}/agent-profiles", key, body, 201,
                     lambda conn: catalog.save_profile(conn, str(project_id), body))

    @router.put(profiles + "/{definition_id}")
    def update_agent_profile(project_id: UUID, definition_id: str, body: ProfileUpdate, service=service_dep,
                             key: str | None = key_header):
        return write(service, f"PUT /projects/{project_id}/agent-profiles/{definition_id}", key, body, 200,
                     lambda conn: catalog.save_profile(conn, str(project_id), body, definition_id))

    @router.get(teams)
    def list_project_teams(project_id: UUID, service=service_dep):
        with service.repo.connect() as conn:
            return {"items": catalog.list_teams(conn, str(project_id))}

    @router.post(teams, status_code=201)
    def save_team_revision(project_id: UUID, body: TeamInput, service=service_dep, key: str | None = key_header):
        return write(service, f"POST /projects/{project_id}/teams", key, body, 201,
                     lambda conn: catalog.save_team(conn, str(project_id), body))
