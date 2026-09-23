# PixelBase frontend guidelines

## Structure

```text
src/
  components/  reusable visual building blocks
  hooks/       reusable React state and browser behavior
  pages/       route-level screens and page-specific UI
  services/    API calls, storage, and external integrations
  styles.css   global tokens and shared styles
```

## Rules

1. Keep `App.jsx` as the composition layer. It decides which page is shown; it should not contain API calls or large page layouts.
2. Put each route-level screen in `pages/`. Pages may compose components and call hooks, but should not own unrelated global behavior.
3. Put repeated UI in `components/`. A component should have one clear responsibility and receive data/actions through props.
4. Put browser or React state reused in more than one place in `hooks/`.
5. Keep all HTTP requests in `services/`. Components should call named service functions such as `login()` rather than constructing `fetch()` requests.
6. Do not duplicate storage keys, API prefixes, headers, or error parsing.
7. Prefer controlled forms with explicit initial state and functional state updates when the next value depends on the previous value.
8. Every interactive control needs an accessible label, keyboard support, and a visible loading/disabled state for asynchronous actions.
9. Use shared CSS tokens for colors, spacing, and typography. Add page-specific styles only when a shared style cannot express the design.
10. Build the frontend after structural changes and add tests when business logic becomes non-trivial.

## Adding a feature

Start with the user-facing page in `pages/`, extract repeated UI into `components/`, move reusable state into `hooks/`, and expose backend calls through `services/`. Update this document when a new convention is introduced.
