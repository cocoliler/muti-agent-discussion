import { useEffect, useRef, useState } from 'react';
import { api } from './discussions';
import { ProfileEditor, ProfilePreview, type ProfileEdit } from './ProfileEditor';
import { TeamEditor } from './TeamEditor';
import { isProjectId, professionalRoles, profilePath, teamPath } from './teamSettings';
import type { Profile, Team, TeamSnapshot } from './teamSettings';
import './teamSettings.css';

function teamLabel(team: Team) { return `${team.name} · v${team.revision}`; }

export function TeamChoice({ project, revisionId, choose, refreshed, manage }: {
  project: string; revisionId: string; choose: (id: string) => void; refreshed: number; manage: () => void;
}) {
  const [teams, setTeams] = useState<Team[]>([]);
  const [error, setError] = useState('');
  useEffect(() => {
    setTeams([]);
    setError('');
    if (!isProjectId(project)) return;
    const controller = new AbortController();
    void api<{items: Team[]}>(teamPath(project), undefined, undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) setTeams(result.items);
    }).catch(err => { if (!controller.signal.aborted) setError(String(err.message ?? err)); });
    return () => controller.abort();
  }, [project, refreshed]);
  const team = teams.find(item => item.team_revision_id === revisionId);
  return <div className="team-choice">
    <label>讨论团队<select value={revisionId} onChange={event => choose(event.target.value)}>
      <option value="">默认协作团队</option>
      {teams.map(item => <option key={item.team_revision_id} value={item.team_revision_id}>{teamLabel(item)}</option>)}
      {!!revisionId && !team && <option value={revisionId}>已选团队版本</option>}
    </select></label>
    <button type="button" disabled={!isProjectId(project)} onClick={manage}>管理角色与团队</button>
    {team && <small>{team.members.map(member => member.name).join('、')}</small>}
    {error && <small role="alert">读取项目团队失败 · {error}</small>}
  </div>;
}

export function TeamSettings({ project, snapshot, initialTab, close, changed }: {
  project: string; snapshot?: TeamSnapshot | null; initialTab: 'teams' | 'profiles' | 'snapshot';
  close: () => void; changed: (team?: Team) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [tab, setTab] = useState(initialTab);
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [teams, setTeams] = useState<Team[]>([]);
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [editProfile, setEditProfile] = useState<ProfileEdit | null>(null);
  const [teamEdit, setTeamEdit] = useState<{ team?: Team } | null>(null);
  const [notice, setNotice] = useState('');
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    const controller = new AbortController();
    setState('loading');
    void Promise.all([
      api<{items: Profile[]}>(profilePath(project), undefined, undefined, controller.signal),
      api<{items: Team[]}>(teamPath(project), undefined, undefined, controller.signal)
    ]).then(([p, t]) => {
      if (controller.signal.aborted) return;
      setProfiles(p.items);
      setTeams(t.items);
      setState('ready');
    }).catch(err => { if (!controller.signal.aborted) { setState('error'); setError(String(err.message ?? err)); } });
    return () => controller.abort();
  }, [project, refresh]);
  function switchTo(next: typeof tab) {
    setTab(next);
    setEditProfile(null);
    setTeamEdit(null);
    setNotice('');
  }
  return <dialog ref={dialog} className="task-dialog team-settings" onClose={close} aria-labelledby="team-settings-title">
    <header><h2 id="team-settings-title">角色与团队</h2><button type="button" aria-label="关闭角色与团队" onClick={() => dialog.current?.close()}>关闭</button></header>
    <nav aria-label="角色与团队视图">
      {snapshot && <button type="button" aria-pressed={tab === 'snapshot'} onClick={() => switchTo('snapshot')}>本次讨论配置</button>}
      <button type="button" aria-pressed={tab === 'teams'} onClick={() => switchTo('teams')}>项目团队</button>
      <button type="button" aria-pressed={tab === 'profiles'} onClick={() => switchTo('profiles')}>角色库</button>
    </nav>
    {tab === 'snapshot' && snapshot ? <section><h3>{snapshot.name ?? '本次讨论配置'} {snapshot.revision && `· v${snapshot.revision}`}</h3>
      <p>本次讨论使用创建时保存的成员和职责。</p>
      {snapshot.members.map(member => <details key={member.instance_id}><summary>{member.name}{member.profile_revision ? ` · v${member.profile_revision}` : ''}</summary>
        <ProfilePreview profile={member} /></details>)}
    </section> : state === 'loading' ? <p role="status">正在读取项目配置…</p> : state === 'error' ? <>
      <p role="alert">{error}</p><button type="button" onClick={() => setRefresh(n => n + 1)}>重试读取</button></> : <>
      {tab === 'profiles' ? editProfile ? <ProfileEditor project={project} edit={editProfile} close={() => setEditProfile(null)}
        onSaved={profile => {
          setProfiles(old => [...old.filter(item => item.definition_id !== profile.definition_id), profile]);
          setEditProfile(null); setNotice(`已保存角色「${profile.name}」v${profile.revision}`); changed();
        }} /> : <section><div className="settings-list-heading"><h3>专业角色库</h3>
        <button type="button" onClick={() => { setNotice(''); setEditProfile({ mode: 'new' }); }}>创建角色</button></div>
        <ul>{profiles.map(profile => <li key={profile.definition_id} className="settings-item">
          <div><strong>{profile.name}</strong><small>{professionalRoles[profile.role]} · v{profile.revision} · {Object.hasOwn(professionalRoles, profile.definition_id) ? '内置模板' : profile.enabled ? '已启用' : '已停用'}</small></div>
          <div className="settings-actions"><button type="button" onClick={() => setEditProfile({ mode: 'view', source: profile })}>查看配置</button>
            <button type="button" onClick={() => setEditProfile({ mode: 'copy', source: profile })}>复制</button>
            {!Object.hasOwn(professionalRoles, profile.definition_id) && <button type="button" onClick={() => setEditProfile({ mode: 'edit', source: profile })}>编辑</button>}</div>
        </li>)}</ul></section> : teamEdit ? <TeamEditor project={project} team={teamEdit.team} profiles={profiles} close={() => setTeamEdit(null)}
          onSaved={team => {
            setTeams(old => [...old.filter(item => item.team_id !== team.team_id), team]);
            setTeamEdit(null); setNotice(`已保存团队「${team.name}」v${team.revision}`); changed(team);
          }} /> : <section><div className="settings-list-heading"><h3>项目团队</h3>
            <button type="button" onClick={() => { setNotice(''); setTeamEdit({}); }}>创建团队</button></div>
          {!teams.length && <p>尚无自定义团队。可从角色库选择成员组建团队。</p>}
          <ul>{teams.map(team => <li className="settings-item" key={team.team_id}><div><strong>{teamLabel(team)}</strong>
            <small>{team.members.map(member => member.name).join('、')}</small></div>
            <button type="button" onClick={() => setTeamEdit({ team })}>编辑团队</button></li>)}</ul>
        </section>}
      {notice && <p role="status">{notice}</p>}
      {!editProfile && !teamEdit && <button type="button" onClick={() => { setNotice(''); setRefresh(n => n + 1); }}>刷新配置</button>}
    </>}
  </dialog>;
}
