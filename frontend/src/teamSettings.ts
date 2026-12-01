export const professionalRoles = { product: '产品', architect: '技术架构', designer: '用户体验' } as const;
export const systemRoles = { host: '主持人', challenger: '质疑者', reviewer: '独立评审' } as const;
export const styles = { concise: '简洁', standard: '标准', detailed: '详细' } as const;

export type ProfessionalRole = keyof typeof professionalRoles;
export type SystemRole = keyof typeof systemRoles;
export type Style = keyof typeof styles;
export type SystemStyles = Partial<Record<SystemRole, Style>>;
export type ProfileBody = {
  role: ProfessionalRole;
  name: string;
  description: string;
  goal: string;
  capabilities: string[];
  focus: string[];
  boundaries: string[];
  custom_instructions: string;
  response_style: Style;
  enabled: boolean;
};
export type Profile = ProfileBody & { definition_id: string; revision: number };
export type MemberRef = { definition_id: string; profile_revision: number };
export type TeamMember = {
  instance_id: string;
  role: string;
  name: string;
  definition_id?: string | null;
  profile_revision?: number | null;
  description?: string;
  goal?: string;
  capabilities?: string[];
  focus?: string[];
  boundaries?: string[];
  custom_instructions?: string;
  response_style?: Style;
};
export type TeamSnapshot = { members: TeamMember[]; name?: string; revision?: number; team_revision_id?: string; system_styles?: SystemStyles };
export type Team = TeamSnapshot & { team_id: string; team_revision_id: string; revision: number; name: string };

export function editableProfile(profile: ProfileBody): ProfileBody {
  const { role, name, description, goal, capabilities, focus, boundaries, custom_instructions, response_style, enabled } = profile;
  return { role, name, description, goal, capabilities, focus, boundaries, custom_instructions, response_style, enabled };
}

export function specialistRefs(team: TeamSnapshot): MemberRef[] {
  return team.members.flatMap(member => Object.hasOwn(professionalRoles, member.role) && member.definition_id && member.profile_revision
    ? [{ definition_id: member.definition_id, profile_revision: member.profile_revision }] : []);
}

export function frozenNames(snapshot: TeamSnapshot | null | undefined, defaults: Record<string, string>) {
  const labels = { ...defaults };
  const counts = new Map<string, number>();
  const totals = new Map<string, number>();
  for (const member of snapshot?.members ?? []) totals.set(member.name, (totals.get(member.name) ?? 0) + 1);
  for (const member of snapshot?.members ?? []) {
    const index = (counts.get(member.name) ?? 0) + 1;
    counts.set(member.name, index);
    labels[member.instance_id] = totals.get(member.name)! > 1 ? `${member.name}（${index}）` : member.name;
  }
  return labels;
}

export const profilePath = (project: string) => `/projects/${encodeURIComponent(project)}/agent-profiles`;
export const teamPath = (project: string) => `/projects/${encodeURIComponent(project)}/teams`;
export const isProjectId = (value: string) => /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(value);

export function restoreProject(saved: string | null, create: () => string) {
  return saved && isProjectId(saved) ? saved : create();
}

export function rememberProject(value: string, save: (id: string) => void) {
  if (isProjectId(value.trim())) save(value.trim());
}
