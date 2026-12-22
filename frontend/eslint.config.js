export default [
  {
    files: ["src/**/*.{js,jsx}"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
      parserOptions: {
        ecmaFeatures: {
          jsx: true,
        },
      },
      globals: {
        window: "readonly",
        document: "readonly",
        localStorage: "readonly",
        sessionStorage: "readonly",
        navigator: "readonly",
        console: "readonly",
        alert: "readonly",
        fetch: "readonly",
        WebSocket: "readonly",
        URL: "readonly",
        Blob: "readonly",
        FileReader: "readonly",
        IntersectionObserver: "readonly",
        atob: "readonly",
        setTimeout: "readonly",
        clearTimeout: "readonly",
        setInterval: "readonly",
        clearInterval: "readonly",
      },
    },
    rules: {
      "no-unused-vars": ["error", { argsIgnorePattern: "^_", varsIgnorePattern: "^[A-Z]" }],
      "no-undef": "error",
      "no-empty": "error",
      "no-unreachable": "error",
      "eqeqeq": ["warn", "smart"],
    },
  },
];
