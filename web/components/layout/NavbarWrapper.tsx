'use client';

import { usePathname } from 'next/navigation';
import Navbar from './Navbar';

export default function NavbarWrapper() {
  const pathname = usePathname();
  // Show navbar on all pages except landing
  if (pathname === '/') return null;
  return <Navbar />;
}
