'use client';

import { useState, useRef, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import Modal from '@/components/ui/Modal';
import Button from '@/components/ui/Button';
import { uploadGarment, getWardrobeImageUrl } from '@/lib/api';
import { CATEGORIES, ALLOWED_TYPES } from '@/lib/constants';
import type { Garment } from '@/types';

interface UploadModalProps {
  open: boolean;
  onClose: () => void;
  onUploaded: (garment: Garment) => void;
}

type Step = 'select' | 'uploading' | 'done';

export default function UploadModal({ open, onClose, onUploaded }: UploadModalProps) {
  const [step, setStep] = useState<Step>('select');
  const [category, setCategory] = useState('uncategorized');
  const [result, setResult] = useState<any>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const reset = () => {
    setStep('select');
    setCategory('uncategorized');
    setResult(null);
  };

  const handleClose = () => {
    reset();
    onClose();
  };

  const handleFile = useCallback(
    async (file: File) => {
      if (!ALLOWED_TYPES.includes(file.type)) return;
      setStep('uploading');
      try {
        const res = await uploadGarment(file, category);
        setResult(res);
        setStep('done');
      } catch {
        setStep('select');
      }
    },
    [category],
  );

  const handleConfirm = () => {
    if (result) {
      onUploaded({
        ...result,
        primary_url: result.original_url,
      });
    }
    handleClose();
  };

  return (
    <Modal open={open} onClose={handleClose} title="Add to Wardrobe">
      <AnimatePresence mode="wait">
        {step === 'select' && (
          <motion.div
            key="select"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="space-y-5"
          >
            {/* Category selector */}
            <div>
              <label className="font-mono text-[0.6rem] text-white/25 tracking-widest uppercase mb-2 block">
                Category
              </label>
              <div className="flex flex-wrap gap-1.5">
                {CATEGORIES.filter((c) => c.value !== 'all').map((c) => (
                  <button
                    key={c.value}
                    onClick={() => setCategory(c.value)}
                    className={`
                      px-3 py-1.5 rounded-lg text-xs font-mono tracking-wider transition-all
                      ${category === c.value
                        ? 'bg-blue-500/20 border border-blue-400/30 text-blue-300'
                        : 'bg-white/[0.03] border border-white/[0.06] text-white/30 hover:text-white/50'
                      }
                    `}
                  >
                    {c.label}
                  </button>
                ))}
              </div>
            </div>

            {/* Upload area */}
            <div
              className="border-2 border-dashed border-white/[0.08] rounded-xl p-8 text-center cursor-pointer hover:border-white/[0.15] hover:bg-white/[0.02] transition-all"
              onClick={() => inputRef.current?.click()}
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
              <svg width="32" height="32" viewBox="0 0 24 24" fill="none" className="mx-auto mb-3 text-white/20">
                <path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
              </svg>
              <p className="text-sm text-white/40">Take a photo or select from gallery</p>
              <p className="text-xs text-white/15 mt-1">You can remove the background later</p>
            </div>
          </motion.div>
        )}

        {step === 'uploading' && (
          <motion.div
            key="uploading"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="py-12 flex flex-col items-center gap-4"
          >
            <div className="w-10 h-10 border-2 border-blue-400/30 border-t-blue-400 rounded-full animate-spin" />
            <span className="font-mono text-xs text-white/30 tracking-wider">
              UPLOADING...
            </span>
          </motion.div>
        )}

        {step === 'done' && result && (
          <motion.div
            key="done"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="space-y-5"
          >
            <div className="aspect-square max-w-[200px] mx-auto rounded-xl overflow-hidden bg-white/[0.02]">
              <img
                src={getWardrobeImageUrl(result.original_url)}
                alt="Uploaded"
                className="w-full h-full object-cover"
              />
            </div>
            <Button variant="primary" size="lg" className="w-full" onClick={handleConfirm}>
              Add to Wardrobe
            </Button>
          </motion.div>
        )}
      </AnimatePresence>
    </Modal>
  );
}
