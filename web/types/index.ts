export interface SearchResult {
  id: number;
  image_path: string;
  category: string;
  score: number;
}

export interface Garment {
  id: string;
  original_url: string;
  clean_url: string | null;
  category: string;
  color: string;
  brand: string;
  notes: string;
  created_at: string;
}

export interface OutfitItem {
  garment_id: string;
  image_url: string;
  category: string;
  position_x: number;
  position_y: number;
  scale: number;
  z_order: number;
}

export interface Outfit {
  id: string;
  name: string;
  created_at: string;
  items: OutfitItem[];
}

export type GarmentCategory =
  | 'all'
  | 'tops'
  | 'bottoms'
  | 'dresses'
  | 'outerwear'
  | 'shoes'
  | 'accessories'
  | 'uncategorized';
