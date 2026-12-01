import { useState } from 'react';
import { useCatalogWrite } from './useCatalogWrite';
import type { MemberRef, Profile, SystemRole, SystemStyles, Team } from './teamSettings';
import { professionalRoles, specialistRefs, systemRoles, teamPath } from './teamSettings';
import { ProfilePreview, StylePicker } from './ProfileEditor';

export function TeamEditor({ project, team, profiles, onSaved, close }: {
  project: string; team?: Team; profiles: Profile[]; onSaved: (team: Team) => void; close: () => void;
}) {
  const write = useCatalogWrite();
  const [name, setName] = useState(team?.name ?? '');
  const [members, setMembers] = useState<MemberRef[]>(() => team ? specialistRefs(team) : []);
  const [systemStyles, setSystemStyles] = useState<SystemStyles>(() => {
    const values: SystemStyles = { ...team?.system_styles };
    for (const member of team?.members ?? []) if (Object.hasOwn(systemRoles, member.role) && member.response_style) {
      values[member.role as SystemRole] = member.response_style;
    }
    return values;
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const unavailable = members.some(ref => !profiles.find(profile => profile.definition_id === ref.definition_id)?.enabled);
  function select(ref: MemberRef, add: boolean) {
    setMembers(old => add ? [...old, ref] : old.filter(member => member.definition_id !== ref.definition_id));
  }
  async function save() {
    if (busy || !name.trim() || !members.length || members.length > 12 || unavailable) return;
    setBusy(true);
    setError('');
    try {
      const next = await write<Team>(teamPath(project), { name: name.trim(), members, system_styles: systemStyles,
        ...(team ? { team_id: team.team_id, expected_revision: team.revision } : {}) });
      onSaved(next);
    } catch (err) { setError(err instanceof Error ? err.message : '团队保存失败'); }
    finally { setBusy(false); }
  }
  return <section className="settings-editor"><h3>{team ? '编辑团队' : '创建团队'}</h3>
    <form onSubmit={event => { event.preventDefault(); void save(); }}><fieldset disabled={busy}>
      <label>团队名称<input required maxLength={60} value={name} onChange={event => setName(event.target.value)} /></label>
      <h4>专业成员 · {members.length}/12</h4>
      <p>选择 1 至 12 位专业成员。同一职业可使用多个独立的角色配置。</p>
      {profiles.map(profile => {
        const id = profile.definition_id;
        const ref = members.find(member => member.definition_id === id);
        const previous = team?.members.find(member => member.definition_id === id && member.profile_revision === ref?.profile_revision);
        return <div className="settings-member" key={id}>
          <label className="settings-check"><input type="checkbox" checked={!!ref} disabled={!ref && (!profile.enabled || members.length >= 12)}
            onChange={event => select({ definition_id: id, profile_revision: profile.revision }, event.target.checked)} />
            {previous?.name ?? profile.name} · {professionalRoles[profile.role]} · v{ref?.profile_revision ?? profile.revision}{!profile.enabled && ' · 已停用'}
          </label>
          {ref && profile.enabled && ref.profile_revision !== profile.revision && <button type="button" onClick={() => setMembers(old => old.map(member =>
            member.definition_id === id ? { ...member, profile_revision: profile.revision } : member))}>更新到 v{profile.revision} · {profile.name}</button>}
          {ref && <details><summary>配置预览</summary><ProfilePreview profile={previous ?? profile} /></details>}
        </div>;
      })}
      <h4>固定系统成员</h4>
      {(Object.keys(systemRoles) as SystemRole[]).map(role => <label className="system-style" key={role}>{systemRoles[role]} · 表达风格
        <StylePicker value={systemStyles[role] ?? 'standard'} onChange={style => setSystemStyles(old => ({ ...old, [role]: style }))} /></label>)}
      {unavailable && <p role="alert">请移除已停用的成员，或先在角色库重新启用。</p>}
      {error && <p role="alert">{error}</p>}
      <div className="settings-actions"><button className="primary" disabled={!name.trim() || members.length < 1 || unavailable}>
        {busy ? '保存中…' : '保存团队版本'}</button><button type="button" onClick={close}>返回团队列表</button></div>
    </fieldset></form></section>;
}
