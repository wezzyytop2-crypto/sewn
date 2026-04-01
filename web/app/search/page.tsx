'use client';

import { useState, useCallback } from 'react';
import { motion } from 'framer-motion';
import ImageDropzone from '@/components/search/ImageDropzone';
import SearchResults from '@/components/search/SearchResults';
import { searchByImage, searchByText } from '@/lib/api';
import type { SearchResult } from '@/types';

export default function SearchPage() {
  const [preview, setPreview] = useState<string | null>(null);
  const [results, setResults] = useState<SearchResult[]>([]);
  const [loading, setLoading] = useState(false);
  const [textQuery, setTextQuery] = useState('');

  const handleImageSearch = useCallback(async (file: File) => {
    const url = URL.createObjectURL(file);
    setPreview(url);
    setLoading(true);
    setResults([]);
    try {
      const res = await searchByImage(file, 20);
      setResults(res);
    } catch (err) {
      console.error('Search failed:', err);
    } finally {
      setLoading(false);
    }
  }, []);

  const handleTextSearch = useCallback(async () => {
    if (!textQuery.trim()) return;
    setPreview(null);
    setLoading(true);
    setResults([]);
    try {
      const res = await searchByText(textQuery.trim(), 20);
      setResults(res);
    } catch (err) {
      console.error('Search failed:', err);
    } finally {
      setLoading(false);
    }
  }, [textQuery]);

  return (
    <div className="min-h-screen bg-[#0a0a0b] pt-20 pb-16">
      <div className="grain" aria-hidden="true" />

      {/* Background glow */}
      <div className="fixed inset-0 pointer-events-none" aria-hidden="true">
        <div className="absolute top-1/3 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[600px] h-[600px] rounded-full bg-blue-500/[0.02] blur-[120px]" />
      </div>

      <div className="relative z-10 max-w-6xl mx-auto px-4 sm:px-6">
        {/* Header */}
        <motion.div
          className="text-center mb-10"
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.8, ease: [0.22, 1, 0.36, 1] }}
        >
          <h1 className="font-serif text-3xl md:text-4xl text-white/90 mb-3">
            Visual Search
          </h1>
          <p className="text-sm text-white/30 font-light max-w-md mx-auto">
            Upload any fashion image and AI will find similar items across thousands of products
          </p>
        </motion.div>

        {/* Search area */}
        <div className="flex flex-col lg:flex-row gap-8 mb-12">
          {/* Image dropzone */}
          <div className="lg:w-1/3">
            <ImageDropzone
              onFileSelect={handleImageSearch}
              preview={preview}
              loading={loading}
            />

            {/* Divider */}
            <div className="flex items-center gap-3 my-5">
              <div className="flex-1 h-px bg-white/[0.06]" />
              <span className="font-mono text-[0.6rem] text-white/15 tracking-widest">OR</span>
              <div className="flex-1 h-px bg-white/[0.06]" />
            </div>

            {/* Text search */}
            <div className="flex gap-2">
              <input
                type="text"
                value={textQuery}
                onChange={(e) => setTextQuery(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleTextSearch()}
                placeholder="Describe what you're looking for..."
                className="flex-1 bg-white/[0.03] border border-white/[0.07] rounded-xl px-4 py-2.5 text-sm text-white/80 placeholder:text-white/20 focus:outline-none focus:border-blue-400/30 transition-colors"
              />
              <button
                onClick={handleTextSearch}
                disabled={!textQuery.trim() || loading}
                className="px-4 py-2.5 rounded-xl bg-blue-500/20 border border-blue-400/30 text-blue-300 text-sm font-medium hover:bg-blue-500/30 transition-all disabled:opacity-30 disabled:pointer-events-none"
              >
                Search
              </button>
            </div>
          </div>

          {/* Results */}
          <div className="lg:w-2/3">
            <SearchResults results={results} loading={loading} />
            {!loading && results.length === 0 && !preview && (
              <div className="flex items-center justify-center h-64">
                <span className="font-mono text-xs text-white/10 tracking-widest">
                  RESULTS APPEAR HERE
                </span>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
