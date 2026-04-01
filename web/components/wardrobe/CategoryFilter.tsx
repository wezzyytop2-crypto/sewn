'use client';

import { motion } from 'framer-motion';
import { CATEGORIES } from '@/lib/constants';

interface CategoryFilterProps {
  selected: string;
  onChange: (value: string) => void;
  counts?: Record<string, number>;
}

export default function CategoryFilter({ selected, onChange, counts }: CategoryFilterProps) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {CATEGORIES.map((cat) => {
        const isActive = selected === cat.value;
        const count = counts?.[cat.value];
        return (
          <button
            key={cat.value}
            onClick={() => onChange(cat.value)}
            className={`
              relative px-3 py-1.5 rounded-lg text-xs font-mono tracking-wider
              transition-all duration-300
              ${isActive
                ? 'bg-blue-500/20 border border-blue-400/30 text-blue-300'
                : 'bg-white/[0.02] border border-white/[0.06] text-white/25 hover:text-white/40 hover:border-white/[0.1]'
              }
            `}
          >
            {cat.label}
            {count !== undefined && (
              <span className={`ml-1.5 ${isActive ? 'text-blue-300/50' : 'text-white/15'}`}>
                {count}
              </span>
            )}
            {isActive && (
              <motion.div
                className="absolute inset-0 rounded-lg border border-blue-400/20"
                layoutId="category-active"
                transition={{ type: 'spring', stiffness: 300, damping: 30 }}
              />
            )}
          </button>
        );
      })}
    </div>
  );
}
