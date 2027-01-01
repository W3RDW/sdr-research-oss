import defaultTheme from "tailwindcss/defaultTheme";

const token = (name) => `rgb(var(--${name}) / <alpha-value>)`;

/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Spline Sans"', ...defaultTheme.fontFamily.sans],
        mono: ['"Spline Sans Mono"', ...defaultTheme.fontFamily.mono],
      },
      // Values live in src/index.css, which switches them between themes.
      colors: {
        surface: token("surface"),
        wash: token("wash"),
        rule: token("rule"),
        ink: { DEFAULT: token("ink"), dim: token("ink-dim") },
        link: token("link"),
        good: token("good"),
        warn: token("warn"),
        // The header and on-air panel stay dark in both themes.
        scope: {
          DEFAULT: token("scope"),
          rule: token("scope-rule"),
          ink: token("scope-ink"),
          dim: token("scope-dim"),
          good: token("scope-good"),
          warn: token("scope-warn"),
          voice: token("scope-voice"),
          cw: token("scope-cw"),
          aprs: token("scope-aprs"),
        },
        mode: {
          voice: token("mode-voice"),
          cw: token("mode-cw"),
          aprs: token("mode-aprs"),
          pager: token("mode-pager"),
          datalink: token("mode-datalink"),
          sstv: token("mode-sstv"),
          eas: token("mode-eas"),
        },
      },
    },
  },
  plugins: [],
};
