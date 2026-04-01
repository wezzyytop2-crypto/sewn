'use client';

import { motion } from 'framer-motion';
import { getImageUrl } from '@/lib/api';
import type { SearchResult } from '@/types';

interface ResultCardProps {
  result: SearchResult;
  index: number;
}

export default function ResultCard({ result, index }: ResultCardProps) {
  const score = Math.round(result.score * 100);

  return (
    <motion.div
      className="group relative rounded-xl overflow-hidden bg-white/[0.025] border border-white/[0.06] hover:border-white/[0.12] transition-all duration-300"
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: index * 0.05, type: 'spring', stiffness: 260, damping: 24 }}
      whileHover={{ y: -3 }}
    >
      {/* Image */}
      <div className="aspect-[3/4] overflow-hidden bg-white/[0.02]">
        <img
          src={getImageUrl(result.image_path)}
          alt={result.category}
          className="w-full h-full object-cover transition-transform duration-500 group-hover:scale-105"
          loading="lazy"
        />
      </div>

      {/* Info overlay */}
      <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-[#0a0a0b]/90 via-[#0a0a0b]/40 to-transparent pt-12 pb-3 px-3">
        <div className="flex items-end justify-between">
          <span className="font-mono text-[0.6rem] text-white/40 tracking-wider uppercase">
            {result.category.replace(/_/g, ' ')}
          </span>
          <span
            className={`
              font-mono text-[0.6rem] px-2 py-0.5 rounded-full
              ${score >= 80
                ? 'bg-green-500/20 text-green-300/80'
                : score >= 60
                  ? 'bg-blue-500/20 text-blue-300/80'
                  : 'bg-white/[0.06] text-white/40'
              }
            `}
          >
            {score}%
          </span>
        </div>
      </div>
    </motion.div>
  );
}
