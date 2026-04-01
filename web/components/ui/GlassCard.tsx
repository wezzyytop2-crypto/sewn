'use client';

import { motion } from 'framer-motion';
import { useRef, useState, useCallback } from 'react';
import { useMotionValue, useSpring, useTransform } from 'framer-motion';

interface GlassCardProps {
  children: React.ReactNode;
  className?: string;
  tilt?: boolean;
  hover?: boolean;
  delay?: number;
  onClick?: () => void;
}

export default function GlassCard({
  children,
  className = '',
  tilt = true,
  hover = true,
  delay = 0,
  onClick,
}: GlassCardProps) {
  const ref = useRef<HTMLDivElement>(null);
  const [hovered, setHovered] = useState(false);

  const mx = useMotionValue(0);
  const my = useMotionValue(0);

  const rx = useSpring(useTransform(my, [-0.5, 0.5], [3, -3]), {
    stiffness: 200,
    damping: 25,
  });
  const ry = useSpring(useTransform(mx, [-0.5, 0.5], [-3, 3]), {
    stiffness: 200,
    damping: 25,
  });

  const onMove = useCallback(
    (e: React.MouseEvent) => {
      if (!ref.current || !tilt) return;
      const r = ref.current.getBoundingClientRect();
      mx.set((e.clientX - r.left) / r.width - 0.5);
      my.set((e.clientY - r.top) / r.height - 0.5);
    },
    [mx, my, tilt],
  );

  const onLeave = useCallback(() => {
    setHovered(false);
    mx.set(0);
    my.set(0);
  }, [mx, my]);

  return (
    <motion.div
      ref={ref}
      className={`group relative ${onClick ? 'cursor-pointer' : ''} ${className}`}
      style={tilt ? { rotateX: rx, rotateY: ry, transformPerspective: 800 } : undefined}
      onMouseMove={onMove}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={onLeave}
      onClick={onClick}
      whileHover={hover ? { y: -3 } : undefined}
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ type: 'spring', stiffness: 260, damping: 24, delay }}
    >
      <div
        className={`
          relative rounded-2xl
          bg-white/[0.025] backdrop-blur-[20px]
          border transition-all duration-500 ease-out
          ${
            hovered
              ? 'border-blue-400/20 shadow-[0_0_40px_rgba(59,130,246,0.06),0_8px_32px_rgba(0,0,0,0.4)]'
              : 'border-white/[0.07] shadow-[0_2px_20px_rgba(0,0,0,0.15)]'
          }
        `}
      >
        <div className="absolute inset-0 rounded-2xl bg-gradient-to-br from-white/[0.03] via-transparent to-transparent pointer-events-none" />
        <div className="relative">{children}</div>
      </div>
    </motion.div>
  );
}
