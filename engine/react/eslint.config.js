import tsParser from "@typescript-eslint/parser";

export default [
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: { parser: tsParser },
    rules: {
      "no-restricted-imports": ["error", {
        patterns: [{ group: ["**/app", "**/app/**", "**/api", "**/api/**", "**/web", "**/web/**", "**/chat", "**/chat/**", "**/memory", "**/memory/**", "**/hermes", "**/hermes/**", "@/*", "@/**", "@implicity/app/**", "@implicity/api/**", "@implicity/web/**", "@implicity/chat/**", "@implicity/memory/**", "@implicity/hermes/**"], caseSensitive: true }],
        paths: ["@implicity/app", "@implicity/api", "@implicity/web", "@implicity/chat", "@implicity/memory", "@implicity/hermes"],
      }],
      "no-restricted-syntax": ["error",
        { selector: "ImportExpression", message: "Dynamic imports are not allowed in the liftable engine package." },
        { selector: "CallExpression[callee.name='require']", message: "CommonJS imports are not allowed in the liftable engine package." },
      ],
    },
  },
];
