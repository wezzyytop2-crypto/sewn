'use client';

import { useState, useCallback, useRef } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { ALLOWED_TYPES, MAX_FILE_SIZE } from '@/lib/constants';

interface ImageDropzoneProps {
  onFileSelect: (file: File) => void;
  preview?: string | null;
  loading?: boolean;
}

export default function ImageDropzone({ onFileSelect, preview, loading }: ImageDropzoneProps) {
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  const handleFile = useCallback(
    (file: File) => {
      if (!ALLOWED_TYPES.includes(file.type)) return;
      if (file.size > MAX_FILE_SIZE) return;
      onFileSelect(file);
    },
    [onFileSelect],
  );

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      setDragging(false);
      const file = e.dataTransfer.files[0];
      if (file) handleFile(file);
    },
    [handleFile],
  );

  const onDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setDragging(true);
  }, []);

  const onDragLeave = useCallback(() => setDragging(false), []);

  return (
    <motion.div
      className={`
        relative w-full max-w-md mx-auto aspect-[4/3] rounded-2xl
        border-2 border-dashed transition-all duration-300 cursor-pointer
        flex items-center justify-center overflow-hidden
        ${dragging
          ? 'border-blue-400/40 bg-blue-500/[0.06]'
          : preview
            ? 'border-white/[0.08] bg-white/[0.02]'
            : 'border-white/[0.08] bg-white/[0.02] hover:border-white/[0.15] hover:bg-white/[0.04]'
        }
      `}
      onDrop={onDrop}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onClick={() => inputRef.current?.click()}
      whileHover={!preview ? { scale: 1.01 } : undefined}
      whileTap={{ scale: 0.99 }}
    >
      <input
        ref={inputRef}
        type="file"
        accept="image/jpeg,image/png,image/webp"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) handleFile(file);
        }}
      />

      <AnimatePresence mode="wait">
        {loading ? (
          <motion.div
            key="loading"
            className="flex flex-col items-center gap-3"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
          >
            <div className="w-8 h-8 border-2 border-blue-400/30 border-t-blue-400 rounded-full animate-spin" />
            <span className="font-mono text-xs text-white/30 tracking-wider">ANALYZING...</span>
          </motion.div>
        ) : preview ? (
          <motion.div
            key="preview"
            className="absolute inset-0"
            initial={{ opacity: 0, scale: 1.05 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0 }}
          >
            <img src={preview} alt="Preview" className="w-full h-full object-contain p-3" />
            <div className="absolute inset-0 bg-gradient-to-t from-[#0a0a0b]/60 via-transparent to-transparent" />
            <span className="absolute bottom-3 left-1/2 -translate-x-1/2 font-mono text-[0.6rem] text-white/30 tracking-wider">
              TAP TO CHANGE
            </span>
          </motion.div>
        ) : (
          <motion.div
            key="empty"
            className="flex flex-col items-center gap-4 p-6"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
          >
            <div className="w-14 h-14 rounded-2xl bg-white/[0.04] border border-white/[0.06] flex items-center justify-center">
              <svg width="24" height="24" viewBox="0 0 24 24" fill="none" className="text-white/40">
                <path d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                <path d="M14 14l1.586-1.586a2 2 0 012.828 0L20 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                <rect x="3" y="3" width="18" height="18" rx="3" stroke="currentColor" strokeWidth="1.5" />
                <circle cx="8.5" cy="8.5" r="1.5" fill="currentColor" />
              </svg>
            </div>
            <div className="text-center">
              <p className="text-sm text-white/60 font-medium mb-1">Drop an image to search</p>
              <p className="text-xs text-white/25 font-light">
                Screenshot from Instagram, photo from the street, runway shot
              </p>
            </div>
            <span className="font-mono text-[0.6rem] text-white/15 tracking-widest">
              JPG &middot; PNG &middot; WEBP
            </span>
          </motion.div>
        )}
      </AnimatePresence>
    </motion.div>
  );
}
