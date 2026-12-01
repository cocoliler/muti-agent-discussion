import { useEffect, useState } from 'react';
import { useCatalogWrite } from './useCatalogWrite';
import { api } from './discussions';
import { editableProfile, professionalRoles, profilePath, styles } from './teamSettings';
import type { Profile, ProfileBody, Style, TeamMember } from './teamSettings';

const listFields = { capabilities: '能力', focus: '关注点', boundaries: '职责边界' } as const;
const fieldKeys = Object.keys(listFields) as (keyof typeof listFields)[];

export function ProfilePreview({ profile }: { profile: Partial<ProfileBody> | TeamMember }) {
  return <dl className="profile-preview">
    {profile.description && <div><dt>职责</dt><dd>{profile.description}</dd></div>}
    {profile.goal && <div><dt>目标</dt><dd>{profile.goal}</dd></div>}
    {fieldKeys.map(key => profile[key]?.length ? <div key={key}><dt>{listFields[key]}</dt><dd>{profile[key]?.join('、')}</dd></div> : null)}
    {profile.custom_instructions && <div><dt>补充指令</dt><dd>{profile.custom_instructions}</dd></div>}
    {profile.response_style && <div><dt>表达风格</dt><dd>{styles[profile.response_style]}</dd></div>}
  </dl>;
}

export function StylePicker({ value, onChange }: { value: Style; onChange: (value: Style) => void }) {
  return <select value={value} onChange={event => onChange(event.target.value as Style)}>
    {Object.entries(styles).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
  </select>;
}

export type ProfileEdit = { source?: Profile; mode: 'new' | 'view' | 'edit' | 'copy' };
export function ProfileEditor({ project, edit, onSaved, close }: {
  project: string; edit: ProfileEdit; onSaved: (profile: Profile) => void; close: () => void;
}) {
  const write = useCatalogWrite();
  const source = edit.source;
  const empty: ProfileBody = { role: 'product', name: '', description: '', goal: '', capabilities: [], focus: [], boundaries: [],
    custom_instructions: '', response_style: 'standard', enabled: true };
  const [form, setForm] = useState<ProfileBody>(() => source ? { ...editableProfile(source),
    ...(edit.mode === 'copy' ? { name: `${source.name.slice(0, 55)} 副本`, enabled: true } : {}) } : empty);
  const [lists, setLists] = useState(() => ({ capabilities: form.capabilities.join('\n'), focus: form.focus.join('\n'), boundaries: form.boundaries.join('\n') }));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [history, setHistory] = useState<Profile[]>([]);
  const [historyError, setHistoryError] = useState('');
  const [showHistory, setShowHistory] = useState(false);
  useEffect(() => {
    if (!showHistory || !source) return;
    const controller = new AbortController();
    void api<{ items: Profile[] }>(`${profilePath(project)}/${encodeURIComponent(source.definition_id)}/revisions`, undefined, undefined, controller.signal)
      .then(result => setHistory(result.items)).catch(err => { if (!controller.signal.aborted) setHistoryError(String(err.message ?? err)); });
    return () => controller.abort();
  }, [showHistory, source, project]);
  function change<K extends keyof ProfileBody>(key: K, value: ProfileBody[K]) {
    setForm(prev => ({ ...prev, [key]: value }));
  }
  const body = { ...form, name: form.name.trim() };
  for (const key of fieldKeys) body[key] = lists[key].split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  const invalidList = fieldKeys.find(key => body[key].length > 12 || body[key].some(item => item.length > 100));
  async function save() {
    if (busy || !body.name || invalidList) return;
    setBusy(true);
    setError('');
    try {
      const updating = edit.mode === 'edit' && source;
      const profile = await write<Profile>(profilePath(project) + (updating ? `/${encodeURIComponent(source.definition_id)}` : ''),
        updating ? { ...body, expected_revision: source.revision } : body, updating ? 'PUT' : undefined);
      onSaved(profile);
    } catch (err) { setError(err instanceof Error ? err.message : '角色保存失败'); }
    finally { setBusy(false); }
  }
  const viewOnly = edit.mode === 'view';
  const heading = { new: '创建专业角色', copy: '复制专业角色', edit: '编辑专业角色', view: '角色配置' }[edit.mode];
  return <section className="settings-editor"><h3>{heading}</h3>
    {viewOnly && source ? <><p>{source.name} · {professionalRoles[source.role]} · v{source.revision} · {source.enabled ? '已启用' : '已停用'}</p>
      <ProfilePreview profile={source} /></> : <form onSubmit={event => { event.preventDefault(); void save(); }}>
      <fieldset disabled={busy}><label>名称<input required maxLength={60} value={form.name} onChange={e => change('name', e.target.value)} /></label>
        <label>职业模板<select value={form.role} disabled={edit.mode === 'edit'} onChange={e => change('role', e.target.value as ProfileBody['role'])}>
          {Object.entries(professionalRoles).map(([id, label]) => <option value={id} key={id}>{label}</option>)}</select></label>
        <label>职责说明<textarea maxLength={500} rows={2} value={form.description} onChange={e => change('description', e.target.value)} /></label>
        <label>目标<textarea maxLength={500} rows={2} value={form.goal} onChange={e => change('goal', e.target.value)} /></label>
        {fieldKeys.map(key => <label key={key}>{listFields[key]}（每行一项）<textarea rows={2} value={lists[key]}
          onChange={e => setLists({ ...lists, [key]: e.target.value })} /></label>)}
        <label>补充指令<textarea maxLength={1200} rows={3} value={form.custom_instructions} onChange={e => change('custom_instructions', e.target.value)} /></label>
        <label>表达风格<StylePicker value={form.response_style} onChange={v => change('response_style', v)} /></label>
        <label className="settings-check"><input type="checkbox" checked={form.enabled} onChange={e => change('enabled', e.target.checked)} />启用此角色</label>
        <details><summary>预览角色配置</summary><ProfilePreview profile={body} /></details>
        {invalidList && <p role="alert">{listFields[invalidList]}最多 12 项，每项最多 100 字。</p>}
        <button className="primary" disabled={!body.name || !!invalidList}>{busy ? '保存中…' : '保存角色'}</button>
      </fieldset></form>}
    {error && <p role="alert">{error}</p>}
    {source && (viewOnly || edit.mode === 'edit') && <details onToggle={event => setShowHistory(event.currentTarget.open)}><summary>角色版本记录</summary>
      {historyError ? <p role="alert">{historyError}</p> : history.length ? history.map(revision => <details key={revision.revision}>
        <summary>v{revision.revision} · {revision.name} · {revision.enabled ? '已启用' : '已停用'}</summary>
        <ProfilePreview profile={revision} /></details>) : <p>正在读取版本…</p>}</details>}
    <button type="button" disabled={busy} onClick={close}>返回角色库</button>
  </section>;
}
