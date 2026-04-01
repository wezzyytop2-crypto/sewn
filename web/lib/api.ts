import { API_BASE } from './constants';
import type { Garment, Outfit, SearchResult } from '@/types';

export async function searchByImage(file: File, topK = 10): Promise<SearchResult[]> {
  const form = new FormData();
  form.append('file', file);
  const res = await fetch(`${API_BASE}/search?top_k=${topK}`, {
    method: 'POST',
    body: form,
  });
  if (!res.ok) throw new Error('Search failed');
  const data = await res.json();
  return data.results;
}

export async function searchByText(query: string, topK = 10): Promise<SearchResult[]> {
  const res = await fetch(`${API_BASE}/search/text?query=${encodeURIComponent(query)}&top_k=${topK}`, {
    method: 'POST',
  });
  if (!res.ok) throw new Error('Search failed');
  const data = await res.json();
  return data.results;
}

export function getImageUrl(path: string): string {
  return `${API_BASE}/images/${encodeURIComponent(path)}`;
}

export function getWardrobeImageUrl(path: string): string {
  return `${API_BASE}${path}`;
}

// ─── Wardrobe ────────────────────────────────────────

export async function uploadGarment(file: File, category: string): Promise<Garment> {
  const form = new FormData();
  form.append('file', file);
  form.append('category', category);
  const res = await fetch(`${API_BASE}/wardrobe/upload`, {
    method: 'POST',
    body: form,
  });
  if (!res.ok) throw new Error('Upload failed');
  return res.json();
}

export async function getGarments(category?: string): Promise<Garment[]> {
  const params = category && category !== 'all' ? `?category=${category}` : '';
  const res = await fetch(`${API_BASE}/wardrobe/garments${params}`);
  if (!res.ok) throw new Error('Failed to fetch garments');
  return res.json();
}

export async function updateGarment(
  id: string,
  updates: Partial<Pick<Garment, 'category' | 'color' | 'brand' | 'notes'>>,
): Promise<void> {
  const params = new URLSearchParams();
  Object.entries(updates).forEach(([k, v]) => {
    if (v !== undefined) params.set(k, v);
  });
  const res = await fetch(`${API_BASE}/wardrobe/garments/${id}?${params}`, {
    method: 'PATCH',
  });
  if (!res.ok) throw new Error('Update failed');
}

export async function deleteGarment(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/wardrobe/garments/${id}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Delete failed');
}

export async function removeBackground(garmentId: string): Promise<{ clean_url: string }> {
  const res = await fetch(`${API_BASE}/wardrobe/garments/${garmentId}/remove-bg`, {
    method: 'POST',
  });
  if (!res.ok) throw new Error('Background removal failed');
  return res.json();
}

export async function findSimilar(garmentId: string, topK = 10): Promise<SearchResult[]> {
  const res = await fetch(`${API_BASE}/wardrobe/garments/${garmentId}/similar?top_k=${topK}`);
  if (!res.ok) throw new Error('Failed to find similar');
  const data = await res.json();
  return data.results;
}

// ─── Outfits ─────────────────────────────────────────

export async function getOutfits(): Promise<Outfit[]> {
  const res = await fetch(`${API_BASE}/wardrobe/outfits`);
  if (!res.ok) throw new Error('Failed to fetch outfits');
  return res.json();
}

export async function createOutfit(
  name: string,
  items: Array<{ garment_id: string; position_x: number; position_y: number; scale: number; z_order: number }>,
): Promise<Outfit> {
  const form = new FormData();
  form.append('name', name);
  form.append('items', JSON.stringify(items));
  const res = await fetch(`${API_BASE}/wardrobe/outfits`, { method: 'POST', body: form });
  if (!res.ok) throw new Error('Failed to create outfit');
  return res.json();
}

export async function deleteOutfit(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/wardrobe/outfits/${id}`, { method: 'DELETE' });
  if (!res.ok) throw new Error('Failed to delete outfit');
}
