// Lints the console's JS and JSX only. The TypeScript files are checked by
// `tsc --noEmit` in the build, which already catches an undefined name there;
// plain JS has no such check, so a missing import ("watcher is not defined")
// used to reach production as a blank screen.
//
// The rule list is deliberately short: the rules that find real crashes. It is
// not a style guide, so nothing here asks for a reformat.
import globals from "globals";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";

export default [
  { ignores: ["dist/**", "node_modules/**"] },
  {
    files: ["src/**/*.{js,jsx}"],
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "module",
      parserOptions: { ecmaFeatures: { jsx: true } },
      globals: { ...globals.browser },
    },
    plugins: { react, "react-hooks": reactHooks },
    rules: {
      // A name that is used but never imported or declared throws a
      // ReferenceError the moment that line runs.
      "no-undef": "error",
      // core no-undef does not look at JSX tags; this does, so a component that
      // was never imported cannot slip through.
      "react/jsx-no-undef": "error",
      "no-unreachable": "error",
      // A hook called conditionally corrupts every hook after it.
      "react-hooks/rules-of-hooks": "error",
      // Only a warning: changing an effect's dependencies changes when it runs.
      "react-hooks/exhaustive-deps": "warn",
    },
  },
  {
    // Vitest runs with globals on (see tsconfig `types`), so the tests call
    // describe/it/expect/vi without importing them.
    files: ["src/**/*.test.{js,jsx}"],
    languageOptions: { globals: { ...globals.vitest, ...globals.node } },
  },
];
