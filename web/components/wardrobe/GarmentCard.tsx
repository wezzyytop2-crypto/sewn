'use client';

import { useState } from 'react';
import { motion } from 'framer-motion';
import { getWardrobeImageUrl, deleteGarment, removeBackground } from '@/lib/api';
import type { Garment } from '@/types';

interface GarmentCardProps {
  garment: Garment;
  index: number;
  onDelete: (id: string) => void;
  onFindSimilar: (id: string) => void;
  onUpdate?: (garment: Garment) => void;
  useClean?: boolean;
}

export default function GarmentCard({
  garment,
  index,
  onDelete,
  onFindSimilar,
  onUpdate,
  useClean = true,
}: GarmentCardProps) {
  const [showActions, setShowActions] = useState(false);
  const [removingBg, setRemovingBg] = useState(false);
  const imageUrl = useClean && garment.clean_url
    ? getWardrobeImageUrl(garment.clean_url)
    : getWardrobeImageUrl(garment.original_url);

  const handleDelete = async () => {
    try {
      await deleteGarment(garment.id);
      onDelete(garment.id);
    } catch (err) {
      console.error('Delete failed:', err);
    }
  };

  const handleRemoveBg = async () => {
    setRemovingBg(true);
    try {
      const res = await removeBackground(garment.id);
      if (onUpdate) {
        onUpdate({ ...garment, clean_url: res.clean_url });
      }
    } catch (err) {
      console.error('BG removal failed:', err);
    }
    setRemovingBg(false);
  };

  return (
    <motion.div
      className="group relative rounded-xl overflow-hidden bg-white/[0.025] border border-white/[0.06] hover:border-white/[0.12] transition-all duration-300"
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: index * 0.04, type: 'spring', stiffness: 260, damping: 24 }}
      onMouseEnter={() => setShowActions(true)}
      onMouseLeave={() => setShowActions(false)}
    >
      {/* Image */}
      <div className="aspect-square overflow-hidden bg-white/[0.02]">
        <img
          src={imageUrl}
          alt={garment.category}
          className="w-full h-full object-contain p-2 transition-transform duration-500 group-hover:scale-105"
          loading="lazy"
        />
      </div>

      {/* Category badge */}
      <div className="absolute top-2 left-2">
        <span className="px-2 py-0.5 rounded-md bg-[#0a0a0b]/70 backdrop-blur-sm font-mono text-[0.55rem] text-white/30 tracking-wider uppercase border border-white/[0.04]">
          {garment.category}
        </span>
      </div>

      {/* BG removal spinner */}
      {removingBg && (
        <div className="absolute inset-0 bg-[#0a0a0b]/80 flex flex-col items-center justify-center gap-2">
          <div className="w-6 h-6 border-2 border-indigo-400/30 border-t-indigo-400 rounded-full animate-spin" />
          <span className="font-mono text-[0.55rem] text-white/30 tracking-wider">REMOVING BG...</span>
        </div>
      )}

      {/* Action overlay */}
      <motion.div
        className="absolute inset-0 bg-gradient-to-t from-[#0a0a0b]/90 via-[#0a0a0b]/20 to-transparent flex items-end p-2.5 gap-1.5"
        initial={false}
        animate={{ opacity: showActions ? 1 : 0 }}
        transition={{ duration: 0.2 }}
      >
        <button
          onClick={() => onFindSimilar(garment.id)}
          className="flex-1 py-1.5 rounded-lg bg-blue-500/20 border border-blue-400/30 font-mono text-[0.6rem] text-blue-300 tracking-wider hover:bg-blue-500/30 transition-all"
        >
          SIMILAR
        </button>
        {!garment.clean_url && (
          <button
            onClick={handleRemoveBg}
            disabled={removingBg}
            className="py-1.5 px-2 rounded-lg bg-indigo-500/15 border border-indigo-400/25 font-mono text-[0.6rem] text-indigo-300/70 tracking-wider hover:bg-indigo-500/25 transition-all disabled:opacity-40"
          >
            BG
          </button>
        )}
        <button
          onClick={handleDelete}
          className="py-1.5 px-2.5 rounded-lg bg-red-500/10 border border-red-400/20 font-mono text-[0.6rem] text-red-300/60 tracking-wider hover:bg-red-500/20 transition-all"
        >
          <svg width="12" height="12" viewBox="0 0 12 12" fill="none">
            <path d="M2 3h8M4.5 3V2a.5.5 0 01.5-.5h2a.5.5 0 01.5.5v1M9 3v6.5a1 1 0 01-1 1H4a1 1 0 01-1-1V3" stroke="currentColor" strokeWidth="0.8" strokeLinecap="round" />
          </svg>
        </button>
      </motion.div>
    </motion.div>
  );
}
