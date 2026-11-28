// U1: the saffron and white theme. styles.css :root uses these SAME values (tests/theme.test.js checks it),
// and every text/background pair below must reach WCAG AA (4.5:1 for normal text).

export const THEME = {
  ink: "#1F2937",            // body text, and the text ON the saffron buttons
  muted: "#4B5563",
  line: "#E5E7EB",
  bg: "#FFFFFF",
  panel: "#F9FAFB",
  card: "#FFFFFF",
  primary: "#F59E0B",        // buttons, active nav, highlights
  "primary-hover": "#FBBF24",
  "primary-pressed": "#D97706",
  "primary-soft": "#FEF3C7",
  link: "#B45309",           // links, hover and focus outline
  ok: "#166534",
  "ok-soft": "#DCFCE7",
  warn: "#92400E",
  "warn-soft": "#FEF3C7",
  bad: "#B91C1C",
  "bad-soft": "#FEE2E2",
  info: "#1E40AF",
  "info-soft": "#DBEAFE",
  memory: "#6B21A8",
  "memory-soft": "#F3E8FF",
};

/** [text, background, where it is used]: each must be at least 4.5:1. */
export const TEXT_PAIRS = [
  ["ink", "bg", "body text"],
  ["ink", "panel", "text on grey panels and the sidebar"],
  ["muted", "bg", "secondary text"],
  ["muted", "panel", "secondary text on panels"],
  ["ink", "primary", "primary button"],
  ["ink", "primary-hover", "primary button, hover"],
  ["ink", "primary-pressed", "primary button, pressed"],
  ["ink", "primary-soft", "active nav item, notes"],
  ["link", "bg", "links and ghost buttons"],
  ["link", "panel", "links on panels"],
  ["ok", "ok-soft", "ok pill"],
  ["warn", "warn-soft", "warning pill and banner"],
  ["bad", "bad-soft", "error note and bad pill"],
  ["bad", "bg", "error text"],
  ["info", "info-soft", "info pill"],
  ["memory", "memory-soft", "memory pill"],
];

/** WCAG 2.x relative luminance of "#RRGGBB". */
export function luminance(hex) {
  const value = hex.replace("#", "");
  const [r, g, b] = [0, 2, 4].map((i) => {
    const c = parseInt(value.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** Contrast ratio of two colours, 1 to 21. */
export function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}
