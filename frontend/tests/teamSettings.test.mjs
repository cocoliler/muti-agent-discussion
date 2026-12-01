import assert from 'node:assert/strict';
import test from 'node:test';
import { editableProfile, frozenNames, rememberProject, restoreProject, specialistRefs } from '../src/teamSettings.ts';
import { agentTeam } from '../src/sidebarModel.ts';
import { selectableRoles } from '../src/directedInteractions.ts';

const snapshot = { members: [
  { instance_id: 'host', role: 'host', name: '主持人', definition_id: 'host', profile_revision: 1 },
  { instance_id: 'agent_a', role: 'product', name: '产品专家', definition_id: 'definition-a', profile_revision: 1 },
  { instance_id: 'agent_b', role: 'product', name: '产品专家', definition_id: 'definition-b', profile_revision: 4 },
] };

test('同名同职业实例在署名、定向选择、待参与列表中保持独立', () => {
  const labels = frozenNames(snapshot, { user: '你' });
  assert.equal(labels.agent_a, '产品专家（1）');
  assert.equal(labels.agent_b, '产品专家（2）');
  const team = agentTeam({ team_snapshot: snapshot, participants: [{ role: 'agent_b', status: 'running', attempt_no: 1 }] });
  assert.deepEqual(team.map(member => [member.role, member.status]), [['host', 'idle'], ['agent_a', 'idle'], ['agent_b', 'running']]);
  const roles = snapshot.members.slice(1).map(m => ({ role: m.instance_id, name: labels[m.instance_id] }));
  const roster = new Set(snapshot.members.map(m => m.instance_id));
  assert.deepEqual(selectableRoles(roles, roster, '', false), roles);
  assert.deepEqual(selectableRoles(roles, roster, '', true, 'agent_b'), [roles[0]]);
});

test('编辑团队保留专业角色固定修订，系统成员仅由服务端补入', () => {
  assert.deepEqual(specialistRefs(snapshot), [{ definition_id: 'definition-a', profile_revision: 1 },
    { definition_id: 'definition-b', profile_revision: 4 }]);
  assert.deepEqual(specialistRefs({ members: [] }), []);
});

test('复制角色不提交原定义编号或服务端修订号', () => {
  const body = { role: 'architect', name: '接口专家', description: '', goal: '', capabilities: ['权限'],
    focus: [], boundaries: [], custom_instructions: '', response_style: 'concise', enabled: true };
  assert.deepEqual(editableProfile({ ...body, definition_id: 'source', revision: 3 }), body);
});

test('首个讨论创建前刷新仍恢复角色库项目，编辑中的非法 UUID 不覆盖已保存值', () => {
  const project = 'd0598069-dcef-4631-b6dc-37d5324c42fb';
  let saved = null;
  const value = restoreProject(saved, () => project);
  rememberProject(value, id => { saved = id; });
  rememberProject('d0598', id => { saved = id; });
  assert.equal(restoreProject(saved, () => { throw Error('不应生成新项目'); }), project);
});

test('旧会话不产生虚构成员且保持原有署名', () => {
  assert.deepEqual(frozenNames(null, { research: '用户研究员' }), { research: '用户研究员' });
  assert.equal(agentTeam({ participants: [{ role: 'research', status: 'done', attempt_no: 1 }] }).length, 1);
});
