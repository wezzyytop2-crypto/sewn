'use client';

import { useState, useEffect, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import Button from '@/components/ui/Button';
import GlassCard from '@/components/ui/GlassCard';
import { getGarments, getOutfits, createOutfit, deleteOutfit, getWardrobeImageUrl } from '@/lib/api';
import type { Garment, Outfit } from '@/types';

interface CanvasItem {
  garment_id: string;
  image_url: string;
  category: string;
  position_x: number;
  position_y: number;
  scale: number;
  z_order: number;
}

export default function OutfitsPage() {
  const [garments, setGarments] = useState<Garment[]>([]);
  const [outfits, setOutfits] = useState<Outfit[]>([]);
  const [canvas, setCanvas] = useState<CanvasItem[]>([]);
  const [outfitName, setOutfitName] = useState('');
  const [dragging, setDragging] = useState<number | null>(null);
  const [dragOffset, setDragOffset] = useState({ x: 0, y: 0 });
  const [saving, setSaving] = useState(false);
  const [tab, setTab] = useState<'builder' | 'saved'>('builder');

  useEffect(() => {
    getGarments().then(setGarments).catch(console.error);
    getOutfits().then(setOutfits).catch(console.error);
  }, []);

  const addToCanvas = (garment: Garment) => {
    const imageUrl = garment.clean_url || garment.original_url;
    setCanvas((prev) => [
      ...prev,
      {
        garment_id: garment.id,
        image_url: imageUrl,
        category: garment.category,
        position_x: 50 + Math.random() * 200,
        position_y: 50 + Math.random() * 200,
        scale: 1,
        z_order: prev.length,
      },
    ]);
  };

  const removeFromCanvas = (index: number) => {
    setCanvas((prev) => prev.filter((_, i) => i !== index));
  };

  const handleCanvasMouseDown = (index: number, e: React.MouseEvent) => {
    e.preventDefault();
    setDragging(index);
    const item = canvas[index];
    setDragOffset({
      x: e.clientX - item.position_x,
      y: e.clientY - item.position_y,
    });
  };

  const handleCanvasMouseMove = useCallback(
    (e: React.MouseEvent) => {
      if (dragging === null) return;
      setCanvas((prev) =>
        prev.map((item, i) =>
          i === dragging
            ? { ...item, position_x: e.clientX - dragOffset.x, position_y: e.clientY - dragOffset.y }
            : item,
        ),
      );
    },
    [dragging, dragOffset],
  );

  const handleCanvasMouseUp = () => setDragging(null);

  const handleSave = async () => {
    if (!outfitName.trim() || canvas.length === 0) return;
    setSaving(true);
    try {
      const items = canvas.map((item, i) => ({
        garment_id: item.garment_id,
        position_x: item.position_x,
        position_y: item.position_y,
        scale: item.scale,
        z_order: i,
      }));
      const outfit = await createOutfit(outfitName.trim(), items);
      setOutfits((prev) => [outfit, ...prev]);
      setCanvas([]);
      setOutfitName('');
    } catch (err) {
      console.error('Save failed:', err);
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteOutfit = async (id: string) => {
    try {
      await deleteOutfit(id);
      setOutfits((prev) => prev.filter((o) => o.id !== id));
    } catch (err) {
      console.error('Delete failed:', err);
    }
  };

  return (
    <div className="min-h-screen bg-[#0a0a0b] pt-20 pb-16">
      <div className="grain" aria-hidden="true" />
      <div className="fixed inset-0 pointer-events-none" aria-hidden="true">
        <div className="absolute bottom-1/4 left-1/3 w-[500px] h-[500px] rounded-full bg-purple-500/[0.015] blur-[120px]" />
      </div>

      <div className="relative z-10 max-w-7xl mx-auto px-4 sm:px-6">
        {/* Header */}
        <motion.div
          className="mb-8"
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
        >
          <h1 className="font-serif text-3xl md:text-4xl text-white/90 mb-2">Outfit Builder</h1>
          <p className="text-sm text-white/30 font-light">
            Drag items from your wardrobe to create looks
          </p>
        </motion.div>

        {/* Tabs */}
        <div className="flex gap-1 mb-6">
          {(['builder', 'saved'] as const).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              className={`
                px-4 py-2 rounded-lg font-mono text-xs tracking-wider uppercase transition-all
                ${tab === t
                  ? 'bg-blue-500/20 border border-blue-400/30 text-blue-300'
                  : 'bg-white/[0.02] border border-white/[0.06] text-white/25 hover:text-white/40'
                }
              `}
            >
              {t === 'builder' ? 'Create' : `Saved (${outfits.length})`}
            </button>
          ))}
        </div>

        {tab === 'builder' && (
          <div className="flex flex-col lg:flex-row gap-6">
            {/* Garment sidebar */}
            <div className="lg:w-48 shrink-0">
              <span className="font-mono text-[0.6rem] text-white/20 tracking-widest uppercase block mb-3">
                Your Items
              </span>
              <div className="flex lg:flex-col gap-2 overflow-x-auto lg:overflow-y-auto lg:max-h-[500px] pb-2 scrollbar-thin">
                {garments.length === 0 ? (
                  <p className="text-xs text-white/15 py-4">No items in wardrobe yet</p>
                ) : (
                  garments.map((g) => {
                    const imageUrl = g.clean_url || g.original_url;
                    return (
                      <button
                        key={g.id}
                        onClick={() => addToCanvas(g)}
                        className="shrink-0 w-16 h-16 lg:w-full lg:h-20 rounded-lg bg-white/[0.03] border border-white/[0.06] overflow-hidden hover:border-white/[0.15] transition-all group"
                      >
                        <img
                          src={getWardrobeImageUrl(imageUrl)}
                          alt={g.category}
                          className="w-full h-full object-contain p-1 group-hover:scale-110 transition-transform"
                        />
                      </button>
                    );
                  })
                )}
              </div>
            </div>

            {/* Canvas */}
            <div className="flex-1">
              <div
                className="relative w-full h-[500px] rounded-2xl bg-white/[0.015] border border-white/[0.06] overflow-hidden cursor-crosshair"
                onMouseMove={handleCanvasMouseMove}
                onMouseUp={handleCanvasMouseUp}
                onMouseLeave={handleCanvasMouseUp}
              >
                {/* Grid pattern */}
                <div
                  className="absolute inset-0 opacity-[0.03]"
                  style={{
                    backgroundImage: `radial-gradient(circle, white 1px, transparent 1px)`,
                    backgroundSize: '20px 20px',
                  }}
                />

                {canvas.length === 0 ? (
                  <div className="absolute inset-0 flex items-center justify-center">
                    <span className="font-mono text-xs text-white/10 tracking-widest">
                      CLICK ITEMS TO ADD
                    </span>
                  </div>
                ) : (
                  canvas.map((item, i) => (
                    <div
                      key={`${item.garment_id}-${i}`}
                      className={`absolute cursor-grab active:cursor-grabbing select-none ${dragging === i ? 'z-50' : ''}`}
                      style={{
                        left: item.position_x,
                        top: item.position_y,
                        transform: `scale(${item.scale})`,
                        zIndex: item.z_order + 1,
                      }}
                      onMouseDown={(e) => handleCanvasMouseDown(i, e)}
                    >
                      <div className="relative w-28 h-28 group">
                        <img
                          src={getWardrobeImageUrl(item.image_url)}
                          alt={item.category}
                          className="w-full h-full object-contain drop-shadow-[0_4px_12px_rgba(0,0,0,0.4)]"
                          draggable={false}
                        />
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            removeFromCanvas(i);
                          }}
                          className="absolute -top-1.5 -right-1.5 w-5 h-5 rounded-full bg-red-500/30 border border-red-400/40 flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity"
                        >
                          <svg width="8" height="8" viewBox="0 0 8 8" fill="none">
                            <path d="M1 1l6 6M7 1L1 7" stroke="white" strokeWidth="1.2" strokeLinecap="round" />
                          </svg>
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>

              {/* Save bar */}
              <div className="flex gap-3 mt-4">
                <input
                  type="text"
                  value={outfitName}
                  onChange={(e) => setOutfitName(e.target.value)}
                  placeholder="Outfit name..."
                  className="flex-1 bg-white/[0.03] border border-white/[0.07] rounded-xl px-4 py-2.5 text-sm text-white/80 placeholder:text-white/20 focus:outline-none focus:border-blue-400/30 transition-colors"
                />
                <Button
                  variant="primary"
                  onClick={handleSave}
                  disabled={!outfitName.trim() || canvas.length === 0 || saving}
                >
                  {saving ? 'Saving...' : 'Save Outfit'}
                </Button>
              </div>
            </div>
          </div>
        )}

        {tab === 'saved' && (
          <div>
            {outfits.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-24 gap-4">
                <span className="font-mono text-xs text-white/10 tracking-widest">NO SAVED OUTFITS</span>
                <Button variant="secondary" onClick={() => setTab('builder')}>
                  Create First Outfit
                </Button>
              </div>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                {outfits.map((outfit, i) => (
                  <motion.div
                    key={outfit.id}
                    initial={{ opacity: 0, y: 20 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ delay: i * 0.05 }}
                  >
                    <GlassCard tilt={false}>
                      <div className="p-4">
                        <div className="flex items-center justify-between mb-3">
                          <h3 className="text-sm font-medium text-white/70">{outfit.name}</h3>
                          <button
                            onClick={() => handleDeleteOutfit(outfit.id)}
                            className="text-white/15 hover:text-red-300/50 transition-colors"
                          >
                            <svg width="14" height="14" viewBox="0 0 14 14" fill="none">
                              <path d="M1 1l12 12M13 1L1 13" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
                            </svg>
                          </button>
                        </div>
                        <div className="flex gap-1.5 overflow-hidden">
                          {outfit.items.slice(0, 4).map((item, j) => (
                            <div
                              key={j}
                              className="w-14 h-14 rounded-lg bg-white/[0.03] overflow-hidden shrink-0"
                            >
                              <img
                                src={getWardrobeImageUrl(item.image_url)}
                                alt={item.category}
                                className="w-full h-full object-contain p-0.5"
                              />
                            </div>
                          ))}
                          {outfit.items.length > 4 && (
                            <div className="w-14 h-14 rounded-lg bg-white/[0.03] flex items-center justify-center shrink-0">
                              <span className="font-mono text-[0.55rem] text-white/20">
                                +{outfit.items.length - 4}
                              </span>
                            </div>
                          )}
                        </div>
                        <span className="block mt-2 font-mono text-[0.55rem] text-white/15 tracking-wider">
                          {outfit.items.length} items
                        </span>
                      </div>
                    </GlassCard>
                  </motion.div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
