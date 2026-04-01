'use client';

import { motion } from 'framer-motion';
import Link from 'next/link';
import GlassCard from '@/components/ui/GlassCard';

const FEATURES = [
  {
    title: 'Visual Search',
    description: 'Upload any photo — a screenshot from Instagram, a street style shot, a runway look — and AI finds matching items across thousands of stores.',
    icon: (
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" className="text-blue-300/60">
        <circle cx="11" cy="11" r="7" stroke="currentColor" strokeWidth="1.5" />
        <path d="M16 16l5 5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        <path d="M8 11l2 2 3-4" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    ),
    href: '/search',
  },
  {
    title: 'Digital Wardrobe',
    description: 'Photograph your clothes and build a digital collection. AI removes backgrounds automatically for clean, organized cataloging.',
    icon: (
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" className="text-indigo-300/60">
        <rect x="3" y="3" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.5" />
        <rect x="14" y="3" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.5" />
        <rect x="3" y="14" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.5" />
        <rect x="14" y="14" width="7" height="7" rx="1.5" stroke="currentColor" strokeWidth="1.5" />
      </svg>
    ),
    href: '/wardrobe',
  },
  {
    title: 'Outfit Builder',
    description: 'Combine items from your wardrobe into complete looks. Drag, position, and save outfit compositions for any occasion.',
    icon: (
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" className="text-purple-300/60">
        <path d="M12 2L2 7l10 5 10-5-10-5z" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
        <path d="M2 12l10 5 10-5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M2 17l10 5 10-5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    ),
    href: '/wardrobe/outfits',
  },
];

export default function Features() {
  return (
    <section className="relative bg-[#0a0a0b] py-24 px-6 sm:px-10">
      {/* Glow */}
      <div className="absolute inset-0 pointer-events-none">
        <div className="absolute top-0 left-1/2 -translate-x-1/2 w-[600px] h-[300px] bg-blue-500/[0.02] blur-[100px] rounded-full" />
      </div>

      <div className="relative z-10 max-w-5xl mx-auto">
        <motion.div
          className="text-center mb-14"
          initial={{ opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          viewport={{ once: true }}
          transition={{ duration: 0.8, ease: [0.22, 1, 0.36, 1] }}
        >
          <span className="font-mono text-[0.6rem] text-blue-300/30 tracking-[0.25em] uppercase mb-4 block">
            The Ecosystem
          </span>
          <h2 className="font-serif text-3xl md:text-4xl text-white/90">
            From inspiration to wardrobe
          </h2>
        </motion.div>

        <div className="grid md:grid-cols-3 gap-5">
          {FEATURES.map((f, i) => (
            <Link key={f.title} href={f.href}>
              <GlassCard delay={i * 0.1} hover>
                <div className="p-7">
                  <div className="w-11 h-11 rounded-xl bg-white/[0.04] border border-white/[0.06] flex items-center justify-center mb-5">
                    {f.icon}
                  </div>
                  <h3 className="text-base font-medium text-white/85 mb-2 tracking-wide">
                    {f.title}
                  </h3>
                  <p className="text-[0.78rem] text-white/30 font-light leading-relaxed">
                    {f.description}
                  </p>
                </div>
              </GlassCard>
            </Link>
          ))}
        </div>
      </div>
    </section>
  );
}
