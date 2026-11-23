# PixelBase frontend design system

The UI is intentionally built in three layers so new screens do not recreate the same styling decisions.

1. `frontend/src/styles/tokens.css` owns visual decisions: colour roles, typography, radii, elevation, animation timing, layout limits, and z-index tiers.
2. `frontend/src/styles/primitives.css` owns reusable controls: `ui-field`, `ui-button`, `ui-label`, `ui-message`, `ui-kicker`, and `ui-icon`.
3. Component and page styles own only structure and context-specific presentation.

## Adding a screen

- Use semantic tokens. Do not introduce literal colours, shadows, radii, or z-index values when a token fits.
- Use a `ui-field` for editable text controls and a `ui-button` variant for actions. Add a new primitive only when it will serve more than one screen.
- Keep a page stylesheet responsible for layout, spacing between sections, and unique visual content—not baseline button or input behaviour.
- Put broad responsive rules beside the component that owns the layout. Prefer `clamp()` and the existing `--page-gutter` token for fluid sizing.

## Component contracts

| Primitive | Use |
| --- | --- |
| `ui-field` | Text inputs and text areas, including their focus ring |
| `ui-button ui-button--primary` | Primary task completion action |
| `ui-button ui-button--ghost` | Secondary or dismissal action |
| `ui-label` | Form label typography |
| `ui-message` / `is-success` | Inline form feedback |
| `ui-kicker` | Small contextual label where it communicates structure |

This keeps interaction states consistent while allowing pages to retain their own composition.
