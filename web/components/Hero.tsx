'use client';

import { useState, useCallback } from 'react';
import { motion } from 'framer-motion';

/* ═══════════════════════════════════════════════════
   FEATURE CARD
   ═══════════════════════════════════════════════════ */

function FeatureCard({
  icon,
  label,
  title,
  description,
  delay = 0,
}: {
  icon: React.ReactNode;
  label: string;
  title: string;
  description: string;
  delay?: number;
}) {
  return (
    <motion.div
      className="bg-[#111114] p-8 sm:p-9 flex flex-col gap-3.5 transition-colors duration-400 hover:bg-[#16161a]"
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.6, delay, ease: [0.22, 1, 0.36, 1] }}
    >
      {/* Icon */}
      <div className="w-9 h-9 rounded-[10px] bg-indigo-500/[0.08] border border-indigo-500/[0.12] flex items-center justify-center">
        {icon}
      </div>

      {/* Label */}
      <span className="font-mono text-[0.62rem] tracking-[0.14em] uppercase text-white/[0.15]">
        {label}
      </span>

      {/* Title */}
      <h3 className="text-[0.95rem] font-medium text-white/[0.88] tracking-[0.01em]">
        {title}
      </h3>

      {/* Description */}
      <p className="text-[0.8rem] leading-[1.65] text-white/[0.35] font-light">
        {description}
      </p>
    </motion.div>
  );
}

/* ═══════════════════════════════════════════════════
   ICONS
   ═══════════════════════════════════════════════════ */

function SearchIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" className="text-indigo-500/70">
      <circle cx="6.5" cy="6.5" r="4.5" />
      <path d="M10 10l4 4" />
    </svg>
  );
}

function ConnectedIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" className="text-indigo-500/70">
      <path d="M8 1v14M1 8h14M4 4l8 8M12 4l-8 8" />
    </svg>
  );
}

function FiltersIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" className="text-indigo-500/70">
      <path d="M2 4h12M2 8h12M2 12h12" />
      <circle cx="5" cy="4" r="1.2" fill="currentColor" stroke="none" />
      <circle cx="10" cy="8" r="1.2" fill="currentColor" stroke="none" />
      <circle cx="7" cy="12" r="1.2" fill="currentColor" stroke="none" />
    </svg>
  );
}

/* ═══════════════════════════════════════════════════
   HERO SECTION
   Matches landing page design: centered layout,
   status pill, logo, tagline, feature grid, notify.
   ═══════════════════════════════════════════════════ */

export default function Hero() {
  const [email, setEmail] = useState('');
  const [status, setStatus] = useState<'idle' | 'sending' | 'done'>('idle');

  const handleSubmit = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      if (!email || status === 'sending') return;
      setStatus('sending');
      try {
        await fetch('https://sewn-notify.sewnnetwork.workers.dev/', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email }),
        });
        setStatus('done');
      } catch {
        setStatus('idle');
      }
    },
    [email, status],
  );

  return (
    <section className="relative w-full min-h-screen bg-[#08080a] overflow-hidden flex flex-col items-center justify-center px-6 py-20">
      {/* ── Film grain ── */}
      <div className="grain" aria-hidden="true" />

      {/* ── AI scanline ── */}
      <motion.div
        className="fixed left-0 right-0 h-px pointer-events-none z-[9998]"
        style={{
          background:
            'linear-gradient(90deg, transparent, rgba(99,102,241,0.25), rgba(99,102,241,0.4), rgba(99,102,241,0.25), transparent)',
          opacity: 0.6,
        }}
        animate={{ top: ['-1px', '100vh'] }}
        transition={{ duration: 8, repeat: Infinity, ease: 'easeInOut' }}
        aria-hidden="true"
      />

      {/* ── Atmospheric glows ── */}
      <div className="absolute inset-0 pointer-events-none" aria-hidden="true">
        <div className="absolute -top-[200px] -left-[100px] w-[600px] h-[600px] rounded-full bg-indigo-500/[0.04] blur-[120px]" />
        <div className="absolute -bottom-[100px] -right-[150px] w-[500px] h-[500px] rounded-full bg-violet-500/[0.03] blur-[120px]" />
        <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[400px] h-[400px] rounded-full bg-indigo-500/[0.025] blur-[120px]" />
      </div>

      {/* ── Content ── */}
      <div className="relative z-20 flex flex-col items-center max-w-[900px] w-full">
        {/* Status pill */}
        <motion.div
          className="inline-flex items-center gap-2 px-4 py-1.5 pl-3 rounded-full bg-indigo-500/[0.08] border border-indigo-500/[0.15] mb-12"
          initial={{ opacity: 0, y: -12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 1, delay: 0.2, ease: 'easeOut' }}
        >
          <span className="w-1.5 h-1.5 rounded-full bg-indigo-500 animate-pulse" />
          <span className="font-mono text-[0.68rem] tracking-[0.12em] uppercase text-indigo-500/80">
            Currently Building
          </span>
        </motion.div>

        {/* Logo */}
        <motion.h1
          className="font-serif text-[clamp(4rem,12vw,9rem)] leading-none tracking-[0.15em] text-white/[0.88] select-none mb-5"
          initial={{ opacity: 0, y: 24 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 1, delay: 0.4, ease: 'easeOut' }}
        >
          SEWN
        </motion.h1>

        {/* Tagline */}
        <motion.p
          className="font-serif text-[clamp(1rem,2.5vw,1.5rem)] text-white/[0.35] tracking-[0.04em] text-center mb-14"
          initial={{ opacity: 0, y: 24 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 1, delay: 0.6, ease: 'easeOut' }}
        >
          Fashion AI Ecosystem
        </motion.p>

        {/* Feature grid */}
        <motion.div
          className="w-full grid grid-cols-1 sm:grid-cols-3 gap-px bg-white/[0.06] border border-white/[0.06] rounded-2xl overflow-hidden"
          initial={{ opacity: 0, y: 24 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 1, delay: 0.8, ease: 'easeOut' }}
        >
          <FeatureCard
            icon={<SearchIcon />}
            label="Visual Search"
            title="Find by Photo"
            description="Upload any image — a screenshot, street photo, or runway shot — and discover matching items across thousands of stores."
            delay={0.9}
          />
          <FeatureCard
            icon={<ConnectedIcon />}
            label="Connected"
            title="All in One Place"
            description="Every brand, every store, every style — connected in a single ecosystem. From inspiration to purchase, seamlessly."
            delay={1.0}
          />
          <FeatureCard
            icon={<FiltersIcon />}
            label="Precision"
            title="Smart Filters"
            description="Refine by brand, category, color, price, and style. AI understands context to surface exactly what you're looking for."
            delay={1.1}
          />
        </motion.div>

        {/* Notify form */}
        <motion.div
          className="mt-12 flex flex-col items-center gap-3.5"
          initial={{ opacity: 0, y: 24 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 1, delay: 1.0, ease: 'easeOut' }}
        >
          <span className="text-[0.78rem] text-white/[0.35] font-light">
            Get notified when we launch
          </span>

          {status === 'done' ? (
            <div className="font-mono text-[0.68rem] tracking-[0.06em] text-indigo-500/80 px-4 py-2.5 rounded-[10px] bg-indigo-500/[0.06] border border-indigo-500/[0.12]">
              You&apos;re in! We&apos;ll notify you at launch.
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="flex rounded-[10px] overflow-hidden border border-white/[0.06]">
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="your@email.com"
                required
                className="bg-[#111114] border-none px-[18px] py-3 font-sans text-[0.8rem] text-white/[0.88] outline-none w-60 placeholder:text-white/[0.15]"
              />
              <button
                type="submit"
                disabled={status === 'sending'}
                className="bg-indigo-500 border-none px-5 py-3 font-mono text-[0.68rem] tracking-[0.08em] uppercase text-white cursor-pointer transition-colors hover:bg-[#5558e6] disabled:opacity-60 disabled:pointer-events-none"
              >
                {status === 'sending' ? 'Sending...' : 'Notify me'}
              </button>
            </form>
          )}
        </motion.div>
      </div>
    </section>
  );
}
