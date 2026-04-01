'use client';

import { useState, useEffect, useCallback } from 'react';
import { motion } from 'framer-motion';
import { useRouter } from 'next/navigation';
import GarmentCard from '@/components/wardrobe/GarmentCard';
import CategoryFilter from '@/components/wardrobe/CategoryFilter';
import UploadModal from '@/components/wardrobe/UploadModal';
import Button from '@/components/ui/Button';
import { getGarments, findSimilar, getImageUrl } from '@/lib/api';
import type { Garment, SearchResult } from '@/types';

export default function WardrobePage() {
  const router = useRouter();
  const [garments, setGarments] = useState<Garment[]>([]);
  const [category, setCategory] = useState('all');
  const [uploadOpen, setUploadOpen] = useState(false);
  const [similarResults, setSimilarResults] = useState<SearchResult[] | null>(null);
  const [loading, setLoading] = useState(true);

  const fetchGarments = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getGarments(category);
      setGarments(data);
    } catch (err) {
      console.error('Failed to fetch garments:', err);
    } finally {
      setLoading(false);
    }
  }, [category]);

  useEffect(() => {
    fetchGarments();
  }, [fetchGarments]);

  const handleDelete = (id: string) => {
    setGarments((prev) => prev.filter((g) => g.id !== id));
  };

  const handleFindSimilar = async (id: string) => {
    try {
      const results = await findSimilar(id, 12);
      setSimilarResults(results);
    } catch (err) {
      console.error('Find similar failed:', err);
    }
  };

  const handleUploaded = () => {
    fetchGarments();
  };

  // Count garments per category
  const counts: Record<string, number> = { all: garments.length };

  return (
    <div className="min-h-screen bg-[#0a0a0b] pt-20 pb-16">
      <div className="grain" aria-hidden="true" />

      <div className="fixed inset-0 pointer-events-none" aria-hidden="true">
        <div className="absolute top-1/4 right-1/4 w-[500px] h-[500px] rounded-full bg-indigo-500/[0.015] blur-[120px]" />
      </div>

      <div className="relative z-10 max-w-6xl mx-auto px-4 sm:px-6">
        {/* Header */}
        <motion.div
          className="flex flex-col sm:flex-row sm:items-end justify-between gap-4 mb-8"
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.8, ease: [0.22, 1, 0.36, 1] }}
        >
          <div>
            <h1 className="font-serif text-3xl md:text-4xl text-white/90 mb-2">
              Your Wardrobe
            </h1>
            <p className="text-sm text-white/30 font-light">
              {garments.length} {garments.length === 1 ? 'item' : 'items'} in your collection
            </p>
          </div>
          <Button variant="primary" onClick={() => setUploadOpen(true)}>
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none">
              <path d="M7 2v10M2 7h10" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
            </svg>
            Add Item
          </Button>
        </motion.div>

        {/* Category filter */}
        <motion.div
          className="mb-6"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ delay: 0.1 }}
        >
          <CategoryFilter selected={category} onChange={setCategory} counts={counts} />
        </motion.div>

        {/* Similar results panel */}
        {similarResults && (
          <motion.div
            className="mb-8 p-5 rounded-2xl bg-white/[0.02] border border-white/[0.06]"
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
          >
            <div className="flex items-center justify-between mb-4">
              <span className="font-mono text-[0.65rem] text-white/25 tracking-widest uppercase">
                Similar items from stores
              </span>
              <button
                onClick={() => setSimilarResults(null)}
                className="text-white/20 hover:text-white/40 transition-colors"
              >
                <svg width="14" height="14" viewBox="0 0 14 14" fill="none">
                  <path d="M1 1l12 12M13 1L1 13" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                </svg>
              </button>
            </div>
            <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-6 gap-2">
              {similarResults.map((r) => (
                <div key={r.id} className="aspect-[3/4] rounded-lg overflow-hidden bg-white/[0.03]">
                  <img
                    src={getImageUrl(r.image_path)}
                    alt={r.category}
                    className="w-full h-full object-cover"
                    loading="lazy"
                  />
                </div>
              ))}
            </div>
          </motion.div>
        )}

        {/* Garment grid */}
        {loading ? (
          <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6 gap-3">
            {Array.from({ length: 12 }).map((_, i) => (
              <div key={i} className="aspect-square rounded-xl bg-white/[0.03] border border-white/[0.04] animate-pulse" />
            ))}
          </div>
        ) : garments.length === 0 ? (
          <motion.div
            className="flex flex-col items-center justify-center py-24 gap-5"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
          >
            <div className="w-20 h-20 rounded-2xl bg-white/[0.03] border border-white/[0.06] flex items-center justify-center">
              <svg width="32" height="32" viewBox="0 0 24 24" fill="none" className="text-white/15">
                <path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
              </svg>
            </div>
            <div className="text-center">
              <p className="text-sm text-white/30 mb-1">Your wardrobe is empty</p>
              <p className="text-xs text-white/15">Upload photos of your clothes to get started</p>
            </div>
            <Button variant="primary" onClick={() => setUploadOpen(true)}>
              Add First Item
            </Button>
          </motion.div>
        ) : (
          <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6 gap-3">
            {garments.map((g, i) => (
              <GarmentCard
                key={g.id}
                garment={g}
                index={i}
                onDelete={handleDelete}
                onFindSimilar={handleFindSimilar}
              />
            ))}
          </div>
        )}
      </div>

      {/* Upload modal */}
      <UploadModal
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        onUploaded={handleUploaded}
      />
    </div>
  );
}
