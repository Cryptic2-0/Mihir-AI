import client from '@/api/client';

export type TagRole = 'engineer' | 'pc' | 'mason' | 'dealer' | 'employee';

export interface TagOption { username: string; name: string; mobile: string | null }
export interface TagValue { party_id: number; username: string; name: string }
export interface ProjectTags { project_id: number; tags: Record<TagRole, TagValue | null> }

export const TAG_ROLES: { role: TagRole; label: string }[] = [
  { role: 'engineer', label: 'Engineer' },
  { role: 'pc', label: 'PC / Contractor' },
  { role: 'mason', label: 'Mason' },
  { role: 'dealer', label: 'Dealer' },
  { role: 'employee', label: 'Employee' },
];

interface Envelope<T> { error: boolean; result: T; msg: string }
function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

export async function getProjectTags(projectId: string): Promise<ProjectTags> {
  const { data } = await client.get<Envelope<ProjectTags>>(`/project-tagging/${projectId}`);
  return unwrap(data);
}

export async function getTagOptions(role: TagRole, projectId?: string): Promise<TagOption[]> {
  const { data } = await client.get<Envelope<TagOption[]>>(`/project-tagging/options/${role}`, {
    params: projectId ? { projectId } : undefined,
  });
  return unwrap(data);
}

// Body maps each role -> the chosen account username (or null to clear).
export async function saveProjectTags(projectId: string, body: Partial<Record<TagRole, string | null>>): Promise<ProjectTags> {
  const { data } = await client.put<Envelope<ProjectTags>>(`/project-tagging/${projectId}`, body);
  return unwrap(data);
}
