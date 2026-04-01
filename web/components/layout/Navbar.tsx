'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { motion } from 'framer-motion';

const NAV_ITEMS = [
  { href: '/', label: 'Home' },
  { href: '/search', label: 'Search' },
  { href: '/wardrobe', label: 'Wardrobe' },
  { href: '/wardrobe/outfits', label: 'Outfits' },
];

export default function Navbar() {
  const pathname = usePathname();

  return (
    <motion.nav
      className="fixed top-0 left-0 right-0 z-40 flex items-center justify-between px-6 md:px-10 py-4"
      initial={{ opacity: 0, y: -10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.6, ease: [0.22, 1, 0.36, 1] }}
    >
      {/* Background blur bar */}
      <div className="absolute inset-0 bg-[#0a0a0b]/70 backdrop-blur-xl border-b border-white/[0.04]" />

      {/* Logo */}
      <Link href="/" className="relative z-10">
        <span className="font-serif text-xl tracking-[0.14em] text-white/90 hover:text-white transition-colors">
          SEWN
        </span>
      </Link>

      {/* Nav links */}
      <div className="relative z-10 flex items-center gap-1">
        {NAV_ITEMS.map(({ href, label }) => {
          const isActive = pathname === href || (href !== '/' && pathname.startsWith(href));
          return (
            <Link
              key={href}
              href={href}
              className={`
                relative px-3 py-1.5 rounded-lg text-xs font-mono tracking-wider uppercase
                transition-all duration-300
                ${isActive
                  ? 'text-blue-300'
                  : 'text-white/30 hover:text-white/60 hover:bg-white/[0.03]'
                }
              `}
            >
              {label}
              {isActive && (
                <motion.div
                  className="absolute bottom-0 left-1/2 -translate-x-1/2 w-4 h-px bg-blue-400/50"
                  layoutId="nav-indicator"
                  transition={{ type: 'spring', stiffness: 300, damping: 30 }}
                />
              )}
            </Link>
          );
        })}
      </div>
    </motion.nav>
  );
}
