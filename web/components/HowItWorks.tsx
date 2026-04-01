'use client';

import { motion } from 'framer-motion';

const STEPS = [
  {
    num: '01',
    title: 'Upload',
    desc: 'Drop a photo or take a picture of any fashion item you like.',
  },
  {
    num: '02',
    title: 'AI Analyzes',
    desc: 'CLIP vision model understands style, color, texture, and silhouette.',
  },
  {
    num: '03',
    title: 'Discover',
    desc: 'Instantly find similar items across thousands of products worldwide.',
  },
];

export default function HowItWorks() {
  return (
    <section className="relative bg-[#0a0a0b] py-24 px-6 sm:px-10">
      <div className="relative z-10 max-w-4xl mx-auto">
        <motion.div
          className="text-center mb-16"
          initial={{ opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          viewport={{ once: true }}
          transition={{ duration: 0.8, ease: [0.22, 1, 0.36, 1] }}
        >
          <span className="font-mono text-[0.6rem] text-white/15 tracking-[0.25em] uppercase mb-4 block">
            How it works
          </span>
          <h2 className="font-serif text-3xl md:text-4xl text-white/90">
            Three steps to find anything
          </h2>
        </motion.div>

        <div className="grid md:grid-cols-3 gap-8">
          {STEPS.map((s, i) => (
            <motion.div
              key={s.num}
              className="text-center"
              initial={{ opacity: 0, y: 20 }}
              whileInView={{ opacity: 1, y: 0 }}
              viewport={{ once: true }}
              transition={{ delay: i * 0.15, duration: 0.8, ease: [0.22, 1, 0.36, 1] }}
            >
              <span className="font-mono text-3xl text-blue-400/10 font-bold block mb-4">
                {s.num}
              </span>
              <h3 className="text-lg font-medium text-white/80 mb-2">{s.title}</h3>
              <p className="text-sm text-white/25 font-light leading-relaxed">{s.desc}</p>

              {/* Connector line */}
              {i < 2 && (
                <div className="hidden md:block absolute top-1/2 right-0 w-8 h-px bg-white/[0.04]" />
              )}
            </motion.div>
          ))}
        </div>

        {/* Bottom CTA */}
        <motion.div
          className="mt-16 text-center"
          initial={{ opacity: 0 }}
          whileInView={{ opacity: 1 }}
          viewport={{ once: true }}
          transition={{ delay: 0.5 }}
        >
          <span className="font-mono text-[0.55rem] text-white/[0.08] tracking-[0.25em] uppercase">
            Powered by OpenCLIP &middot; FAISS &middot; BiRefNet
          </span>
        </motion.div>
      </div>
    </section>
  );
}
