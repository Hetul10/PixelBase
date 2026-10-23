# Frontend UI Code Review

## Current structure

The frontend uses React pages, components, hooks, services, and CSS files. Authentication now uses reusable form controls, Home has focused content components, and Profile has separate avatar and crop dialog components.

## Findings

### High priority

- [ ] Reformat every remaining JSX and CSS file. The main CSS files are still dense and need a formatter pass.
- [ ] Extract the remaining profile editor form into a dedicated `ProfileForm` component.
- [x] Extract shared form controls from login and signup into `TextField`, `PasswordField`, `FormMessage`, and `SubmitButton`.
- [ ] Reuse the shared form controls in the profile editor after extracting `ProfileForm`.
- [x] Fix visible text encoding issues in UI icons and labels by using SVG icons and valid text.

### Medium priority

- [x] Move inline avatar SVG generation and crop calculations into `utils/avatar.js`.
- [x] Route default-avatar preview fetching through `services/profile.js`.
- [x] Add explicit loading, error, and empty states to `HomePage`.
- [x] Make the home-page date dynamic and statistics reusable; keep post/follower values static until those APIs exist.
- [ ] Add frontend component and interaction tests for authentication, profile editing, duplicate usernames, avatar editing, and the account menu.

### Accessibility and interaction polish

- [x] Add keyboard Escape handling and focus management for avatar dialogs.
- [x] Close the account dropdown when clicking outside it or changing route.
- [x] Add visible focus styles to custom buttons and links.
- [x] Ensure status and error messages use live-region behavior.

## Recommended next order

1. Format the remaining CSS files.
2. Extract `ProfileForm` and reuse the shared form controls.
3. Add frontend tests.

## Current assessment

The UI is functional and the frontend build passes. The main remaining work is code organization and test coverage, not a React architecture problem.
