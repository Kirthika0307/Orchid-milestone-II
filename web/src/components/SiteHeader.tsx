"use client";

import Image from "next/image";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";

import { useCompare } from "@/context/CompareContext";

const links = [
  { href: "/", name: "Search" },
  { href: "/compare", name: "Compare" },
  { href: "/trends", name: "Trends" },
  { href: "/sources", name: "Sources" },
  { href: "/about", name: "About" },
];

export function SiteHeader() {
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);
  const { ids } = useCompare();

  return (
    <header className="site-header">
      <div className="header-inner">
        <Link className="brand" href="/" aria-label="OMII home">
          <span className="brand-mark">
            <Image src="/logo.jpg" alt="" width={50} height={50} priority />
          </span>
          <span className="brand-word">OMII</span>
        </Link>
        <nav className="desktop-nav" aria-label="Primary navigation">
          {links.map((link) => (
            <Link
              aria-current={pathname === link.href ? "page" : undefined}
              className={`nav-link ${pathname === link.href ? "active" : ""}`}
              href={link.href}
              key={link.href}
            >
              {link.name}
              {link.name === "Compare" && ids.length > 0 && (
                <span className="nav-count">{ids.length}</span>
              )}
            </Link>
          ))}
        </nav>
        <button
          aria-expanded={menuOpen}
          aria-label={menuOpen ? "Close navigation" : "Open navigation"}
          className="menu-toggle"
          onClick={() => setMenuOpen((open) => !open)}
          type="button"
        >
          <span aria-hidden="true">{menuOpen ? "×" : "☰"}</span>
        </button>
      </div>
      {menuOpen && (
        <nav className="mobile-nav" aria-label="Mobile navigation">
          {links.map((link) => (
            <Link
              aria-current={pathname === link.href ? "page" : undefined}
              className={`nav-link ${pathname === link.href ? "active" : ""}`}
              href={link.href}
              key={link.href}
              onClick={() => setMenuOpen(false)}
            >
              {link.name}
              {link.name === "Compare" && ids.length > 0 && (
                <span className="nav-count">{ids.length}</span>
              )}
            </Link>
          ))}
        </nav>
      )}
    </header>
  );
}
