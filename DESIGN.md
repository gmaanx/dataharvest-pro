# Design System — DataHarvest Pro (Roomy-Inspired Desktop Utility)

## 1. Visual World & Surface Mode
- **Mode**: Operate (Desktop Utility — PySide6 / Qt Widgets with custom QPainter controls).
- **Primary Visual Reference**: Roomy (`krezio/roomy`) dark-first minimalist Windows desktop utility.
- **Anti-References**: Analytics dashboards, SaaS admin panels, permanent sidebars, multi-card KPI grids, charts/sparklines, glassmorphism, neon accents, blue/purple primary buttons, eyebrows/kickers above headings, or emoji icons.

## 2. Color Tokens
| Token | Hex | Purpose |
|---|---|---|
| `bg.window` | `#121214` | Primary window canvas |
| `bg.card` | `#19191B` | Primary rounded card surface |
| `bg.elevated` | `#222225` | Secondary surface, icon wells, subtle hover pills |
| `border.subtle` | `#27272A` | 1px card and input hairline borders |
| `border.focus` | `#52525B` | Keyboard focus and active input border |
| `text.primary` | `#F4F4F5` | Headlines, hero numerals, primary labels |
| `text.secondary` | `#A1A1AA` | Screen subtitles and plain-English descriptions |
| `text.muted` | `#71717A` | Captions, reassurance notes, secondary metadata |
| `action.primary.bg` | `#F4F4F5` | Primary action button fill |
| `action.primary.fg` | `#18181B` | Primary action button label & icon |
| `action.primary.hover` | `#E4E4E7` | Primary button hover fill |
| `accent.progress` | `#F4C65E` | Active progress bar fill & warm status pill |
| `accent.amber.bg` | `#2A2315` | Subtle warm pill background |
| `status.success` | `#6EE7B7` | Muted emerald green indicator |
| `status.success.bg` | `#13261E` | Subtle success pill background |
| `status.error` | `#FCA5A5` | Muted coral red indicator |
| `status.error.bg` | `#291618` | Subtle error pill background |

## 3. Typography & Hierarchy
- **Font Family**: `Segoe UI` (Windows native crisp UI face) with `tnum` tabular numerals on counters.
- **Page Headline**: `34px` Bold (`700`), `#F4F4F5`, no kicker/eyebrow above it.
- **Page Description**: `15px` Regular (`400`), `#A1A1AA`, comfortable line height.
- **Hero Counter**: `38px` Bold (`700`), `#F4F4F5`, tabular figures, paired with `15px` `#71717A` inline unit text.
- **Card Title**: `15px` DemiBold (`600`), `#F4F4F5`.
- **Body / Controls**: `13.5px`–`14px` Medium/Regular.
- **Captions & Metadata**: `12px` Regular, `#71717A`.

## 4. Spatial Composition & Motion
- **Title Bar**: Minimal 42px top bar — brand mark + `DataHarvest Pro` on the left; subtle monochromatic SVG icon buttons (`Explorer`, `History`, `Settings`) + native window controls on the right.
- **Content Column**: Centered `760px` max-width container (`1040px` only inside Data Explorer view), generous outer whitespace, `24–28px` internal card padding, `14–16px` card corner radius, single dominant primary action per screen aligned left below the card stack with calm reassurance micro-copy beside it.
- **Motion**: `160–220ms` OutCubic transitions for progress bar value interpolation, count-up hero numbers, screen cross-fades, and collapsible detail disclosures; respects reduced-motion settings.
