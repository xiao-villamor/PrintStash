/** @type {import("tailwindcss").Config} */
module.exports = {
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        border: "var(--border)",
        "border-strong": "var(--border-strong)",
        "overlay-scrim": "var(--overlay-scrim)",
        plate: "var(--plate)",
        input: "var(--input)",
        "field-surface": "var(--field-surface)",
        "field-edge": "var(--field-edge)",
        ring: "var(--ring)",
        background: "var(--background)",
        foreground: "var(--foreground)",
        primary: {
          DEFAULT: "var(--primary)",
          foreground: "var(--primary-foreground)",
        },
        secondary: {
          DEFAULT: "var(--secondary)",
          foreground: "var(--secondary-foreground)",
        },
        destructive: {
          DEFAULT: "var(--destructive)",
          foreground: "var(--destructive-foreground)",
          action: {
            DEFAULT: "var(--destructive-action)",
            foreground: "var(--destructive-action-foreground)",
            hover: "var(--destructive-action-hover)",
          },
        },
        muted: {
          DEFAULT: "var(--muted)",
          foreground: "var(--muted-foreground)",
        },
        accent: {
          DEFAULT: "var(--accent)",
          foreground: "var(--accent-foreground)",
        },
        popover: {
          DEFAULT: "var(--popover)",
          foreground: "var(--popover-foreground)",
        },
        "popover-hover": "var(--popover-hover)",
        card: {
          DEFAULT: "var(--card)",
          foreground: "var(--card-foreground)",
        },
        "primary-hover": "var(--primary-hover)",
        "primary-soft": "var(--primary-soft)",
        success: {
          DEFAULT: "var(--success)",
          foreground: "var(--success-foreground)",
        },
        warning: {
          DEFAULT: "var(--warning)",
          foreground: "var(--warning-foreground)",
        },
      },
      fontFamily: {
        sans: ["var(--font-sans)", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["var(--font-mono)", "ui-monospace", "monospace"],
      },
      boxShadow: {
        dialog: "0 20px 60px var(--dialog-shadow)",
      },
      borderRadius: {
        DEFAULT: "var(--radius)",
        lg: "var(--radius-popover)",
        md: "var(--radius)",
        sm: "var(--radius)",
      },
      fontSize: {
        field: "0.8125rem",
        "2xs": "0.6875rem",
        "3xs": "0.625rem",
      },
      zIndex: {
        floating: "30",
        nav: "40",
        dropdown: "50",
        overlay: "100",
      },
      transitionTimingFunction: {
        out: "var(--ease-out)",
        "in-out": "var(--ease-in-out)",
        settle: "var(--ease-content-settle)",
      },
      scale: { "content-enter": "var(--scale-content-enter)" },
      transitionDuration: {
        press: "var(--duration-press)",
        fast: "var(--duration-fast)",
        slow: "var(--duration-slow)",
      },
    },
  },
};
