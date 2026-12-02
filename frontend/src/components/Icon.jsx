/** U1: small inline SVG icons (no icon library). Decorative: the button or link next to it carries the name. */
const PATHS = {
  home: "M3 11l9-8 9 8M5 10v10h5v-6h4v6h5V10",
  chat: "M4 5h16v11H8l-4 4z",
  list: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
  ticket: "M3 8a2 2 0 002-2h14a2 2 0 002 2v2a2 2 0 000 4v2a2 2 0 00-2 2H5a2 2 0 00-2-2v-2a2 2 0 000-4z",
  headset: "M4 15v-3a8 8 0 0116 0v3M4 15h3v5H4zM17 15h3v5h-3z",
  check: "M4 12l5 5L20 6",
  folder: "M3 6h6l2 2h10v11H3z",
  mail: "M3 6h18v12H3zM3 7l9 6 9-6",
  database: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  users: "M9 11a4 4 0 100-8 4 4 0 000 8zM2 21v-1a6 6 0 0114 0v1M17 11a3 3 0 000-6M22 21v-1a5 5 0 00-4-4.9",
  file: "M6 3h8l4 4v14H6zM14 3v4h4",
  shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z",
  chart: "M4 20V4M4 20h16M8 16v-5M12 16V8M16 16v-3",
  clock: "M12 21a9 9 0 100-18 9 9 0 000 18zM12 7v5l3 2",
  user: "M12 12a4 4 0 100-8 4 4 0 000 8zM4 21v-1a8 8 0 0116 0v1",
  menu: "M4 6h16M4 12h16M4 18h16",
  close: "M6 6l12 12M18 6L6 18",
  collapse: "M15 6l-6 6 6 6",
  expand: "M9 6l6 6-6 6",
  search: "M11 18a7 7 0 100-14 7 7 0 000 14zM21 21l-5-5",
  logout: "M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10",
  cart: "M3 4h2l2 11h11l2-8H6M9 20h.01M17 20h.01",
  flow: "M5 3h6v5H5zM13 16h6v5h-6zM8 8v4h8v4",
};

export default function Icon({ name, size = 18 }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={PATHS[name] ?? PATHS.file} />
    </svg>
  );
}

/** The ProcureMate mark: a saffron rounded square with a white check (decorative). */
export function Logo({ size = 28 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <rect width="32" height="32" rx="8" fill="#F59E0B" />
      <path d="M9 16.5l4.5 4.5L23 11" fill="none" stroke="#1F2937" strokeWidth="3" strokeLinecap="round"
        strokeLinejoin="round" />
    </svg>
  );
}
