/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'ui-sans-serif', 'system-ui', 'sans-serif'],
      },
      colors: {
        // The real HIVA brand palette (services/ai/librechat/client/src/style.css) — HIVA
        // green as primary, HIVA gold as the accent, not a generic invented blue.
        brand: {
          50: '#e6f0ec',
          100: '#c1dbd0',
          200: '#8fbba7',
          500: '#0a5c3f',
          600: '#04402c',
          700: '#033322',
          900: '#022017',
        },
        gold: {
          50: '#faf3e8',
          100: '#f0ddb8',
          400: '#d1a15e',
          500: '#be8c43',
          600: '#a3762f',
        },
      },
    },
  },
  plugins: [],
};
