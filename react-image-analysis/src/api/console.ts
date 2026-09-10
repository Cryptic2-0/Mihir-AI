import client from '@/api/client';
import type { AllMeta, DbKey, ListQuery, ListResult, Option, Row } from '@/types';

interface Envelope<T> {
  error: boolean;
  result: T;
  msg: string;
}

function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

export interface DatabaseInfo {
  key: DbKey;
  label: string;
}

// The databases the backend serves, in its own order. Driving the nav off this
// means adding one under node-buildyn-crm/src/databases/ needs no change here.
export async function getDatabases(): Promise<DatabaseInfo[]> {
  const { data } = await client.get<Envelope<DatabaseInfo[]>>('/databases');
  return unwrap(data);
}

export async function getMeta(): Promise<AllMeta> {
  const { data } = await client.get<Envelope<AllMeta>>('/meta');
  return unwrap(data);
}

export async function listRows(db: DbKey, table: string, params: ListQuery): Promise<ListResult> {
  const { data } = await client.get<Envelope<ListResult>>(`/${db}/${table}`, { params });
  return unwrap(data);
}

export async function getRow(db: DbKey, table: string, id: string): Promise<Row> {
  const { data } = await client.get<Envelope<Row>>(`/${db}/${table}/${id}`);
  return unwrap(data);
}

export async function createRow(db: DbKey, table: string, body: Row): Promise<Row> {
  const { data } = await client.post<Envelope<Row>>(`/${db}/${table}`, body);
  return unwrap(data);
}

export async function updateRow(db: DbKey, table: string, id: string, body: Row): Promise<Row> {
  const { data } = await client.put<Envelope<Row>>(`/${db}/${table}/${id}`, body);
  return unwrap(data);
}

export async function deleteRow(db: DbKey, table: string, id: string): Promise<null> {
  const { data } = await client.delete<Envelope<null>>(`/${db}/${table}/${id}`);
  return unwrap(data);
}

export async function getOptions(db: DbKey, table: string, label?: string, q?: string, filter?: string): Promise<Option[]> {
  const { data } = await client.get<Envelope<Option[]>>(`/${db}/${table}/options`, { params: { label, q, filter } });
  return unwrap(data);
}
