'use client';

import { motion, AnimatePresence } from 'framer-motion';
import ResultCard from './ResultCard';
import type { SearchResult } from '@/types';

interface SearchResultsProps {
  results: SearchResult[];
  loading?: boolean;
}

export default function SearchResults({ results, loading }: SearchResultsProps) {
  if (loading) {
    return (
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-3">
        {Array.from({ length: 8 }).map((_, i) => (
          <div
            key={i}
            className="aspect-[3/4] rounded-xl bg-white/[0.03] border border-white/[0.04] animate-pulse"
          />
        ))}
      </div>
    );
  }

  if (results.length === 0) return null;

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      transition={{ duration: 0.3 }}
    >
      <div className="flex items-center gap-3 mb-4">
        <span className="font-mono text-[0.65rem] text-white/20 tracking-widest uppercase">
          {results.length} matches found
        </span>
        <div className="flex-1 h-px bg-white/[0.04]" />
      </div>

      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-3">
        <AnimatePresence>
          {results.map((result, i) => (
            <ResultCard key={result.id} result={result} index={i} />
          ))}
        </AnimatePresence>
      </div>
    </motion.div>
  );
}
