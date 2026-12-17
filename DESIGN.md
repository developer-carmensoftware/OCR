---
name: Carmen AI Automation
description: AI-powered accounting automation for Carmen Cloud ERP
colors:
  carmen-blue: "oklch(0.4714 0.1794 258.7)"
  carmen-blue-light: "oklch(0.95 0.014 258.7)"
  carmen-blue-mid: "oklch(0.88 0.04 258.7)"
  carmen-blue-dark: "oklch(0.4 0.18 258.7)"
  process-teal: "oklch(0.5852 0.1706 253.27)"
  process-teal-light: "oklch(0.95 0.014 253.27)"
  alert-rose: "oklch(0.666 0.2013 24.11)"
  alert-rose-light: "oklch(0.95 0.025 24.11)"
  alert-rose-mid: "oklch(0.84 0.08 24.11)"
  caution-amber: "oklch(0.78 0.15 75)"
  caution-amber-light: "oklch(0.97 0.025 75)"
  caution-amber-mid: "oklch(0.9 0.08 75)"
  success-emerald: "oklch(0.7515 0.1117 188.43)"
  success-emerald-light: "oklch(0.96 0.025 188.43)"
  surface-body: "oklch(0.9 0.014 258.7)"
  surface-card: "oklch(1 0 0)"
  surface-muted: "oklch(0.95 0.008 258.7)"
  ink-primary: "oklch(0.16 0.02 258.7)"
  ink-secondary: "oklch(0.33 0.018 258.7)"
  ink-tertiary: "oklch(0.56 0.016 258.7)"
  ink-quaternary: "oklch(0.7 0.014 258.7)"
  border-subtle: "oklch(0.91 0.008 258.7)"
  border-raised: "oklch(0.84 0.01 258.7)"
typography:
  headline:
    fontFamily: "Inter, -apple-system, sans-serif"
    fontSize: "1.05rem"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "-0.01em"
  title:
    fontFamily: "Inter, IBM Plex Sans Thai, -apple-system, sans-serif"
    fontSize: "0.9rem"
    fontWeight: 700
    lineHeight: 1.3
    letterSpacing: "-0.015em"
  body:
    fontFamily: "Inter, IBM Plex Sans Thai, -apple-system, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.65
  label:
    fontFamily: "Inter, IBM Plex Sans Thai, sans-serif"
    fontSize: "0.68rem"
    fontWeight: 700
    lineHeight: 1.3
    letterSpacing: "0.08em"
  data:
    fontFamily: "IBM Plex Mono, monospace"
    fontSize: "0.83rem"
    fontWeight: 400
    lineHeight: 1.4
    letterSpacing: "-0.01em"
rounded:
  xs: "4px"
  sm: "6px"
  md: "9px"
  lg: "14px"
  xl: "20px"
  pill: "100px"
spacing:
  xs: "0.35rem"
  sm: "0.65rem"
  md: "1.25rem"
  lg: "1.75rem"
  xl: "2.5rem"
components:
  button-primary:
    backgroundColor: "{colors.carmen-blue}"
    textColor: "oklch(1 0 0)"
    rounded: "{rounded.md}"
    padding: "0.65rem 1.5rem"
  button-primary-hover:
    backgroundColor: "{colors.carmen-blue-dark}"
    textColor: "oklch(1 0 0)"
  button-outline:
    backgroundColor: "{colors.surface-card}"
    textColor: "{colors.ink-secondary}"
    rounded: "{rounded.md}"
    padding: "0.65rem 1.25rem"
  button-outline-hover:
    backgroundColor: "{colors.carmen-blue-light}"
    textColor: "{colors.carmen-blue}"
  button-danger:
    backgroundColor: "{colors.alert-rose-light}"
    textColor: "{colors.alert-rose}"
    rounded: "{rounded.md}"
    padding: "0.65rem 1.25rem"
  button-danger-hover:
    backgroundColor: "{colors.alert-rose}"
    textColor: "oklch(1 0 0)"
  badge-info:
    backgroundColor: "{colors.carmen-blue-light}"
    textColor: "{colors.carmen-blue}"
    rounded: "{rounded.pill}"
    padding: "0.28rem 0.7rem"
  badge-success:
    backgroundColor: "{colors.success-emerald-light}"
    textColor: "{colors.success-emerald}"
    rounded: "{rounded.pill}"
    padding: "0.28rem 0.7rem"
  badge-warning:
    backgroundColor: "{colors.caution-amber-light}"
    textColor: "{colors.caution-amber}"
    rounded: "{rounded.pill}"
    padding: "0.28rem 0.7rem"
  badge-error:
    backgroundColor: "{colors.alert-rose-light}"
    textColor: "{colors.alert-rose}"
    rounded: "{rounded.pill}"
    padding: "0.28rem 0.7rem"
---

# Design System: Carmen AI Automation

## 1. Overview

**Creative North Star: "The Instrument Panel"**

Carmen AI Automation is a tool where the stakes are real: extracted numbers go directly into GL entries. Every pixel is a readout, not a decoration. Surfaces recede. Headers read like panel labels. Numbers appear in monospace so they cannot be misread. Motion conveys state, not atmosphere. The work demands precision, so the tool is precise.

The system rejects the SaaS playbook. It has no gradient text, no hero metrics with big numbers and gradient accents, no celebratory animations for routine accounting tasks, and no enterprise-legacy chrome (thick borders, beige fills, Sage-era form controls). The palette is restrained: one brand accent, used to mark state and not to state an identity. Color says "this needs your attention" or "this is confirmed", never "look how polished we are."

Thai and English get equal care. IBM Plex Sans Thai sits alongside Inter in every font stack. Vendor names, GL labels, and invoice text arrive in Thai, and every layout decision accounts for that. A field that truncates English correctly must truncate Thai correctly too, with matching line-height and line-break behavior.

**Key Characteristics:**
- Surfaces recede; data leads. Card chrome is minimal so extracted values stand out.
- Mono for amounts, Inter/IBM Plex Sans Thai for everything else. The split is structural.
- Color = state. Carmen Blue marks the active action or current step. Teal, Emerald, Rose, and Amber mark AP module context, success, error, and caution respectively. None of them decorate.
- Dark mode is fully supported. Every token has a dark variant, and no surface uses raw hex that breaks at night.
- Workflow-first layout. Every screen belongs to a step in the document-processing flow. Navigation moves users forward and adds no extra screens.
- 44px minimum tap targets on mobile. Accounting tools are used on tablets, so touch size matters.

---

## 2. Colors: The Carmen Palette

A restrained two-accent system: one identity accent (Carmen Blue, primary actions and current state), one module accent (Process Teal, AP invoice screens and info states), plus a four-color semantic set for document-validation feedback. Neutrals carry the brand hue at low chroma instead of being pure gray.

### Primary

- **Carmen Blue** (`oklch(0.4714 0.1794 258.7)`): The single brand accent. Used for primary buttons, active step indicators, focus rings, hover states on interactive rows, and current-selection borders. Every control the user acts on uses Carmen Blue. Because it appears nowhere else, it reads as a call to action.
- **Carmen Blue Light** (`oklch(0.95 0.014 258.7)`): Tinted surface for primary-tinted states (hovered rows, selected bank options, button hover backgrounds, active step badge fills). Never a base background; use it only as a fill that responds to state.
- **Carmen Blue Mid** (`oklch(0.88 0.04 258.7)`): Border color for primary-tinted surfaces. Separates the tinted fill from the neutral surroundings without requiring a shadow.
- **Carmen Blue Dark** (`oklch(0.4 0.18 258.7)`): Hover state for primary buttons only. 120ms transition from base to dark.

### Secondary

- **Process Teal** (`oklch(0.5852 0.1706 253.27)`): The AP invoice module accent and the system's info semantic color. Appears as the module accent in the header (`data-module="ap-invoice"`), as the button-success variant (post-submission actions), and in info status badges. It is slightly greener than Carmen Blue, so the two are easy to tell apart despite the similar hue.
- **Process Teal Light** (`oklch(0.95 0.014 253.27)`): Tinted surface for teal-state fills, same role as Carmen Blue Light within the AP invoice context.

### Tertiary (Semantic Vocabulary)

Four-color semantic set. Each color has a light surface variant and a mid border variant. Use them only for document-validation state, never for decoration.

- **Alert Rose** (`oklch(0.666 0.2013 24.11)`): Error, destructive actions, missing required cells in the review table, the danger button fill on hover. In the review table, a missing cell shows rose text on a rose-light background with a rose-mid dashed border, so errors are hard to miss.
- **Caution Amber** (`oklch(0.78 0.15 75)`): Warning states, mapping alerts when GL codes need attention, the warning modal icon. Never used as an action color.
- **Success Emerald** (`oklch(0.7515 0.1117 188.43)`): Completed step indicators (the step-num gets a gradient from Emerald to #34d399), the active upload border, success badges, and the "System Online" dot on the home page. The step-num gradient (`linear-gradient(135deg, var(--emerald) 0%, #34d399 100%)`) is the one deliberate gradient in the system, reserved for "this step is done."

### Neutral

The gray scale is not pure gray. Every neutral carries a trace of Carmen Blue's hue (258.7°) at chroma 0.005–0.022, so surfaces belong to the same system without looking tinted.

- **Surface Body** (`oklch(0.9 0.014 258.7)`): Page background. Darker than a typical "near-white" at L 0.9, so cards at L 1.0 stand clearly apart.
- **Surface Card** (`oklch(1 0 0)`): Card background (pure white). Used for panel-cards, data-cards, and modal boxes. White on the body color gives depth without relying on shadows alone.
- **Surface Muted** (`oklch(0.95 0.008 258.7)`): Secondary surface inside cards: card title bars, table header rows, form action bars. Lower chroma than the body, slightly cooler than the card face.
- **Ink Primary** (`oklch(0.16 0.02 258.7)`): Headings, module card names, modal titles, confirmed-value text. Near-black with a hint of brand hue.
- **Ink Secondary** (`oklch(0.33 0.018 258.7)`): Card title text, body copy in cards, data table cell values. Slightly lighter than primary ink.
- **Ink Tertiary** (`oklch(0.56 0.016 258.7)`): Subtitles, helper text, placeholder equivalents, table header labels, bank option names. Verify against surface-card (white): passes WCAG AA at ≥4.5:1.
- **Ink Quaternary** (`--text-4`, `oklch(0.64 0.014 258.7)`): The quietest text layer. Version strings, elapsed-time readouts, secondary metadata. **This tier tops out at ~3.2:1 and can never reach AA.** It was `oklch(0.7 …)` and measured 2.67:1 across 70+ call sites until 2026-08-19. Put anything a user has to read on Ink Tertiary, and use Quaternary only for decoration.
- **Border Subtle** (`--border`): Card borders, table cell separators, separator lines. Low-contrast by design (1.19:1); it gives structure, not decoration. **No longer used for form controls.** See Border Input.
- **Border Input** (`--border-input`, `oklch(0.16 0.02 258.7 / 0.46)`): Form-control boundaries only: inputs, selects, textareas, the bottom-border fields, and the hover-revealed border on ledger inputs. 3.21:1 on card, which is what WCAG 1.4.11 requires of a control boundary. Deliberately stronger than Border Subtle, because a field the user must find is not a divider.
- **Border Raised** (`oklch(0.84 0.01 258.7)`): Emphasized borders: outline button edges, modal outline, step separator borders. Slightly darker than subtle, and marks interactive boundaries.

**The One Voice Rule.** Carmen Blue appears on ≤15% of any given screen. When every action and every active state uses the same color, that color keeps its meaning. Do not use Carmen Blue for decorative gradients, section dividers, or inactive-state backgrounds.

**The No-Raw-Hex Rule.** All color values must reference a CSS custom property from `:root`. Never hardcode a hex or OKLCH value directly in component code. Dark mode works because every token has a `[data-theme='dark']` override.

**The Three Tiers Rule.** Every semantic color has up to three tiers, and using the wrong one breaks the system. Bare `--rose` / `--amber` / `--emerald` / `--teal` are **surface and border** values: chips, badge borders, icons, indicator dots. `--*-text` is the **foreground** tier for text on the matching `-light` surface. `--*-fill` is the **solid-button** tier, dark enough to carry white in *both* themes.

**Amber has no fill tier, and must not be given one.** Caution Amber is never an action color (see Tertiary above), so nothing should ever need a solid amber button. If you find yourself reaching for one, the button is the mistake.

The tiers are not interchangeable, and a wrong choice fails silently. Before 2026-08-19 four filled buttons used the bare tier as their background:

| Button | Was | Fix |
| --- | --- | --- |
| `.btn-success` hover ("Generate Invoice → Carmen") | **1.41:1** | `--emerald-fill`, 7.01:1 |
| `.btn-primary` in dark mode | **3.23:1** | `--primary-fill`, 4.88:1 |
| `.btn-overwrite`, `.btn-danger:hover` | 4.27:1 | `--rose-fill`, 5.98:1 |
| `.modal-warning .btn-confirm` | **2.18:1** | button colour deleted — see below |

**Modal confirm buttons are Carmen Blue, whatever the modal's type.** The 56px icon carries success / warning / error, and the button does not repeat it. Each type used to recolor `.btn-confirm` as well, which gave the app's most common dialog (32 `type: 'warning'` call sites) a solid amber OK button. Dark mode hid this, because its `.btn-confirm` rule is `!important` and painted all four blue. A dialog that genuinely destroys or abandons work opts in with `CustomModal`'s `confirmVariant="danger"`.

`npm run contrast` (`frontend/scripts/contrast-audit.mjs`) parses these tokens straight out of `base.css` and exits non-zero if any pair drops under its floor: 4.5:1 for text and button labels, 3:1 for control boundaries and large text. **Add a row to it whenever you add a tier.** Looking at a swatch cannot catch this. Measuring can.

---

## 3. Typography

**Body Font:** Inter (300/400/500/600/700/800), -apple-system, sans-serif
**Thai Body Font:** IBM Plex Sans Thai (300/400/500/600/700). It loads alongside Inter and applies to Thai-script content through the shared font stack. All three faces come from the single Google Fonts `<link>` in `index.html`; there is no `@import` anywhere in the CSS, and adding one puts the whole type system a round trip behind the page.
**Data/Mono Font:** IBM Plex Mono (400/500)

**Character:** Inter carries the interface: navigation, labels, body, buttons. IBM Plex Mono carries the data: amounts, account codes, document numbers, elapsed times. The pairing is functional. The switch from proportional to monospaced type means "this is a number you should verify," and is not a style choice. IBM Plex Sans Thai matches Inter's weight range and humanist feel, so Thai and Latin text sit together on one line without clashing.

### Hierarchy

- **Headline** (700, 1.05rem, lh 1.2, ls -0.01em): Modal titles, card section headings, step titles within wizards. Compact, because this is product UI, not editorial. Never above ~1.3rem outside the home hero.
- **Title** (700, 0.9–1.0rem, lh 1.3, ls -0.015em): Module card names, data card titles, confirmation screen titles. The main visual anchor inside a card.
- **Body** (400–500, 0.875rem, lh 1.65): Descriptive text, module card descriptions, modal messages, how-to steps. Max line length 65ch for prose. Tables and form labels run denser.
- **Label** (700, 0.68–0.72rem, UPPERCASE, ls 0.06–0.12em): Form field labels, table column headers, step badge text, card eyebrows. Short (under 4 words), uppercase, tracked. Use it only for labels, never for body copy or headings.
- **Data** (IBM Plex Mono 400–500, 0.8–0.85rem, lh 1.4, ls -0.01em): All financial amounts, account codes, document numbers, bank codes, version strings, elapsed time readouts. Right-aligned for numeric columns. It signals "this is a value, not prose."

**The Mono Signal Rule.** IBM Plex Mono appears only on values the user must verify: amounts, codes, dates in `DD/MM/YYYY` format, status strings, elapsed timers. It does not appear on headings, button labels, or descriptive text. If a piece of text is formatted in mono, it is data. If it is data, it must be in mono.

**The Scale Ceiling Rule.** No heading in the product exceeds `clamp(2.1rem, 5vw, 2.6rem)` (the home page h1). Module-internal headings are capped at 1.1rem. Product UI organizes and does not shout.

---

## 4. Elevation

The system uses layered shadows tinted with the brand-blue hue. Shadows are not neutral gray. Every layer carries a trace of `oklch(0.25 0.03 258.7)` at low opacity, which ties elevated surfaces to the brand color. Cards sit above the body through three things: (1) background value contrast (card = L 1.0 vs. body = L 0.9), (2) a multi-layer outer shadow, and (3) an inset highlight (`inset 0 1px 0 rgba(255,255,255,0.9)`) that creates a subtle top-edge lift.

### Shadow Vocabulary

- **Shadow XS** (`0 0.0625rem 0.125rem oklch(0.25 0.03 258.7 / 0.04)`): Micro-lift for small UI elements. File-info strips, row-count badges, small tool buttons.
- **Shadow SM** (`0 0.0625rem 0.25rem ... / 0.07, 0 0.0625rem 0.125rem ... / 0.04`): Default card shadow. Module cards and panel cards at rest. Combined with the inset highlight.
- **Shadow MD** (`0 0.25rem 0.5rem ... / 0.09, 0 0.125rem 0.25rem ... / 0.05`): Hover state on cards, document preview toolbar. Replaces SM on hover.
- **Shadow LG** (`0 0.5rem 0.875rem ... / 0.09, 0 0.25rem 0.375rem ... / 0.05`): Hover state on elevated cards, floating dropdowns, active-step panel-card pulse. Signals that the element is interactive.
- **Shadow XL** (`0 1rem 1.5rem ... / 0.09, 0 0.5rem 0.625rem ... / 0.04`): Modals and loading overlays. The deepest shadow in the system.
- **Shadow Primary** (`0 4px 18px oklch(0.4714 0.1794 258.7 / 0.2)`): Exclusive to primary buttons and the active step indicator. Carmen Blue glow; not used on neutral surfaces.
- **Shadow Teal** (`0 4px 16px oklch(0.5852 0.1706 253.27 / 0.18)`): Exclusive to the success/teal button variant (post-submission action). Same construction as Shadow Primary.

**The Flat-By-Default Rule.** Shadows appear only on surfaces that contain or represent interactive content (cards the user acts on, buttons, active inputs). Structural surfaces (dividers, separators, empty containers) are flat. A shadow means something is interactive or elevated, so do not put one on decorative elements.

**The One-Layer-of-Blur Rule.** Backdrop blur (`backdrop-filter: blur`) is reserved for the sticky app-header (14px), modal overlays (16px), toast containers (16px), and the OCR loading overlay (8px). Never apply it to cards, panels, or inline UI. Decorative glassmorphism is prohibited.

---

## 5. Components

### Buttons

Buttons use a 9px radius (rounded.md) across all variants. The shape is the same everywhere, with no square-cornered or fully-rounded variants.

- **Primary** (`.btn-primary`): Carmen Blue fill, white text, 0.65rem/1.5rem padding, shadow-primary glow. The most prominent element on any screen. Hover: darkens to carmen-blue-dark, lifts 2px. Active: scales to 0.97. Disabled: 0.42 opacity, no shadow, no transform.
- **Submit** (`.btn-submit`): Identical to primary; used specifically in form-actions footers. Padding 0.65rem/1.5rem. Always the rightmost button in form-actions.
- **Outline** (`.btn-outline`): White card-bg fill, border-raised border, ink-secondary text. Hover: carmen-blue-light fill, carmen-blue text, carmen-blue-mid border. The secondary action on any given screen.
- **Cancel** (`.btn-cancel`): White fill, border-raised border, ink-tertiary text. Hover: gray-50 fill, gray-400 border, ink-secondary text. Never carries a shadow.
- **Success** (`.btn-success`): `--emerald-fill` fill, white text, shadow-sm. Used only for post-**completion** actions, the ones a user reaches *after* the posting succeeded ("View JV in Carmen", "Return to Carmen"). **Not** for the submit that does the posting: both wizards' submit-to-Carmen buttons are `.btn-primary`, because a button that is about to attempt something must not use the colour that means it worked. Its fill comes from `--emerald-fill`, not `--emerald`. The bare tier is for badges, icons and borders and is far too light to carry white.
- **Danger** (`.btn-danger`): Alert-rose-light fill, alert-rose text, alert-rose-mid border. Hover: fills to solid rose with white text. For destructive confirmation actions (overwrite, delete row).
- **Destructive Solid** (`.btn-overwrite`): Alert-rose fill, white text. For the most severe destructive action on a screen, where danger-soft is not enough. Use it sparingly: at most one per destructive flow.
- **Icon** (`.btn-icon`): 36×36px, rounded.md, white fill, border-raised border. Hover: primary-light fill, carmen-blue text and border. Used for toolbar actions, re-extract, and secondary controls within cards.

### Status Badges

Pill-shaped (rounded.pill), 0.72rem text, 600 weight. Semantic colors only. Each badge has one meaning everywhere.

- **Info**: carmen-blue-light fill, carmen-blue text, carmen-blue-mid border. "ACTIVE" modules, current-step indicators.
- **Success**: success-emerald-light fill, success-emerald text, emerald border. "Posted", "Complete" states.
- **Warning**: caution-amber-light fill, amber text, amber-mid border. GL mapping alerts, quota warnings.
- **Error/Danger**: alert-rose-light fill, alert-rose text, rose-mid border.
- **Neutral**: gray-200 fill, ink-tertiary text, gray-300 border. "COMING SOON" and inactive-module tags.

### Cards / Containers

Two card species: **panel-card** (user works inside it, interactive content) and **data-card** (displays extracted data, less interactive).

- **Panel Card** (`.panel-card`): card-bg fill, subtle border (`rgba(255,255,255,0.7)`, semi-transparent so the body color shows through slightly), 14px radius (rounded.lg), 1.5rem padding. Multi-layer shadow: inset highlight + outer layers. Hover: shadow upgrades from SM to LG equivalent; lifts 2px. The active step has a `pulse-ring` outline animation in Carmen Blue; the upload-active state uses Emerald.
- **Data Card** (`.data-card`): Identical shadow and fill to panel-card. No hover transform, because data cards are not pointer targets. Has a card-title bar (surface-muted fill, 0.875rem/600/ink-secondary) that separates the header from the body. Card-body padding 1.5rem; card-body-flush is 0 for table-adjacent surfaces.
- **Module Card** (`.module-card`): Home page only. Rounded.xl (20px), box-shadow-sm, `--card-accent` CSS variable overrides border and arrow color per module. Banner area (96px, surface-muted fill) holds the icon. Hover: lifts 3px, border shifts to card-accent color, arrow circle fills with card-accent. Coming-soon variant: 0.3 grayscale filter, no hover interaction.
- **Modal Box** (`.modal-box`): Rounded.xl, shadow-xl, 2.5rem/2.25rem padding. 420px max-width, backdrop-blur(16px) overlay. Entry animation: `modalScaleIn` (scale 0.95 + 12px Y → normal, 300ms expo-out). Centered icon with semantic color variant (info/success/warning/error), each a 52px rounded.lg icon container.

### Inputs / Fields

Two input paradigms coexist:

- **Bottom-border field** (`.form-field input`): Transparent background, no box, `border-bottom: 1.5px solid border-subtle`. Focus: border-bottom shifts to carmen-blue. Inter/IBM Plex Sans Thai 0.9rem, 500 weight, ink-primary text. Used in the header form section (company info, dates, document number) where the user fills in a form rather than operates a control.
- **Bordered table input** (`.detail-input`): transparent fill, transparent border at rest, rounded.sm. Hover: border-subtle border appears, white fill. Focus: carmen-blue border, carmen-blue-light fill. IBM Plex Mono 0.83rem. Used inside the review data table so values read as a ledger, not a form.
- **Modal input** (`.modal-input`): Bordered with 8px radius, 1.5px border-subtle border. Focus: carmen-blue border, `0 0 0 3px carmen-blue-light` focus ring. Background `var(--bg-2, #f9fafb)`.

All inputs use the same focus treatment: carmen-blue border + (where applicable) carmen-blue-light ring or fill. The ring width is 3px via `box-shadow: 0 0 0 3px`. No outline; focus-visible is handled via CSS `outline: 2.5px solid var(--primary)`.

### Navigation

- **App Header** (`.app-header`): Sticky at `top: 0.75rem`, z-index 50. Backdrop-blur 14px + saturate 1.4 over a semi-transparent card-bg fill. Rounded.xl. Contains: back button (pill shape, muted-bg, scales to module-accent on hover), separator, logo box (38×38px rounded.md in module-accent color, white logo SVG), brand text (eyebrow label + module title), and actions slot. A 1px gradient line along the bottom edge runs from transparent to module-accent and back to transparent, as a subtle module marker.
- **Step Wizard** (`.step-wizard`): Pill bar below the header. It is **not** sticky: `.step-wizard-wrap` is an `overflow-x: auto` scroller so the steps can slide horizontally on narrow screens, and `position: sticky` does not survive inside a scroll container. Making it stick means restructuring the wrapper first. Card-bg fill, rounded.xl, border-subtle border, shadow-sm. Steps show: number (22px circle in IBM Plex Mono), label (hidden on mobile except active). Active step: Framer Motion animated pill in Carmen Blue wraps the active step; text is white. Done step: emerald text, gradient-filled step-num circle. Separator: 2px border-subtle line, max 40px wide.
- **Back Button** (`.app-header-back`): Pill (100px radius), 32px height, muted-bg fill. Hover: fills with module-accent-soft, text and border shift to module-accent, arrow icon slides 2px left.

### Signature: Upload Drop Zone

The drop zone (`.upload-drop`) is the most distinctive component. It uses a subtle diagonal gradient from near-white to a faint purple tint (`rgba(240,236,255,0.4)`). This is the one deliberate surface tint in the system, and it sets the zone apart from the surrounding neutral surfaces and invites a drop.

States:
- At rest: dashed border-raised border, gradient fill, gray icon, gray hint text in IBM Plex Mono.
- Hover: solid carmen-blue border, carmen-blue-light fill, `0 0 0 3px primary-glow` ring, icon lifts and turns blue, icon scales 1.1.
- Drag-over: border becomes solid, ring increases to 4px, shadow-md adds depth, zone scales 1.01.
- Dropping (file released): scales down briefly to 0.98 (120ms fast ease) before confirming.

### Signature: Loading Overlay

The OCR loading overlay (`.ocr-loading-overlay`) uses `backdrop-filter: blur(8px)` over a dark scrim (`rgba(15,23,42,0.6)`). The loading box is white with shadow-xl and a 3px shimmer gradient (`linear-gradient(90deg, carmen-blue, process-teal)`) animating across the top edge. This primary-to-teal shimmer signals that the AI is processing. It appears only here and on the extraction status strip.

### Settings pages

A settings screen reads like an instrument panel, not like a long form. `#/CreditCardOCR/email-settings` (2026-10-01, `styles/pages/email-settings.css`) set the pattern, and the next settings screen reuses it. References: Shopify Polaris app-settings layout, Stripe settings, Dext supplier rules.

- **Status line first.** One full-width strip under the page header answers "is it working". A state dot (8px, with a 3px ring in the tone's `-light` or `-mid` tier) sits beside one bold sentence and a tabular-numerals meta line. When the answer is no, the strip turns Caution Amber (`--amber-light` fill, `--amber-mid` border) and lists the next steps as amber-outlined pills. Each pill moves focus to the control that answers it. No hero metric: the count is a line, not a number tile.
- **Two-column sections.** Each section is a grid with an intro column (≈15rem) and a control column (`1fr`), separated from the next by a hairline (`--border`) and `--space-6` above and below. The intro holds a 1rem/700 title and a one-sentence description in **Ink Secondary**: it sits on the page background, where Ink Tertiary measures under AA. The controls sit in one card per section (`--card-bg`, hairline border, `--radius-lg`, `--shadow-sm`). Below 768px the intro stacks above its card. A single column of titled cards was tried and read as cramped, so keep the intro column.
- **Help behind (i), not under the field.** Inside the cards the page shows state, controls and errors only: our own staff set these screens up at onboarding, and a paragraph under every field was clutter. Each field's explanation sits behind an info button beside its label (`InfoTip`: a 24px hit area around a 14px Info icon, quiet `--text-2`, Carmen Blue only on hover or focus). It opens on hover or focus, wraps at 18rem, closes on Escape, and is read through `aria-describedby`. It sits outside the `<label>`, so the input's accessible name stays the label alone. A section's one-sentence purpose stays visible in the intro column.
- **Switch rows.** A setting that is on or off is a row: title (0.875rem/600) with its (i) on the left, the `ui-switch` on the right, both on one line (56px minimum). Rows in one card are divided by hairlines. No nested cards and no toggle tiles.
- **Summary-row lists.** A collection of records, such as bank rules, is one row per record. The identity sits in mono (code over name), then the key attributes, values as mono chips, a status icon, and a chevron. The row's own on/off switch sits outside its button, so no control is nested inside another. Every column track is fixed or fractional, never `auto`, so a row's icon cannot shift its neighbours out of line with the header. A record the server refused is flagged "Needs attention" on its row. A switched-off record steps back by ink (`color-mix(in oklch, var(--text-3) 70%, var(--text-2))`, ≥5.3:1 in both themes), never by opacity.
- **Records are edited in a dialog and saved on their own.** Clicking a row, or the list's Add button, opens one dialog shared by add and edit. The dialog is 560px wide, full screen at ≤640px (lift the toaster above its footer there). It has a title, the record's fields in a two-up grid, and a footer with a destructive action at the start and Cancel + the primary action at the end. The primary action is disabled until required fields are filled, and it **saves that record immediately**. The page's other fields go out as the server last confirmed them, so an unsaved edit elsewhere is neither sent nor lost. A row's switch saves the same way. A refusal keeps the dialog open with the message under the field. Escape, the backdrop and Cancel close it, asking first if something was typed. Focus starts on the first field, Tab stays inside, and focus returns to the opener. Listen for keys on the document: a button disabled mid-save drops focus to `<body>`. A dialog that opens on its own (after an error, say) is not allowed.
- **One save bar, for everything that is not a record.** The page's other fields form one dirty form with one Save. The bar sits at the end of the page and reads "No unsaved changes" until the first edit. Then it pins to the bottom edge, its border darkens to `--border-input`, and it rises in (`translateY(8px)` + opacity, 240ms, `--ease`). Labels are verb + object, sentence case: "Save changes", "Discard changes". A link that leaves the page asks before dropping unsaved edits.
- **Copy rules.** Mono only for values the user copies or checks: addresses, codes, tax IDs, filename patterns. A stored secret is state, so it shows as the field's placeholder ("Stored. Leave blank to keep it."), not as help text. Rare actions go behind a fold (`<details>`, chevron, no native marker).

### Record dialog (shared)

The record dialog above is one component: `shared/components/ui/Dialog.tsx` + `shared/hooks/useDialogFocus.ts` + `styles/components/dialog.css` (2026-10-07, lifted from RuleDialog for `#/admin/api-keys`). A new dialog that edits, creates or confirms a record uses it. Do not build another shell. RuleDialog and PaymentMappingDialog still carry their own copies, deliberately (the `ponytail:` note in `Dialog.tsx`): move each over the next time it is touched, not before.

- **Shell.** Portal to `<body>`, `aria-modal`, title in the header (Headline, 1.05rem/700) over a hairline, a scrolling body, a footer over a hairline. Card-bg fill, `--radius-lg`, `--shadow-xl`, width `min(560px, 100% - 2rem)`, height capped at `min(90vh, 720px)`. Backdrop is `--foreground` at 38%, no blur. Arrives by fade (180ms) + 12px rise (220ms, `--ease`), leaves at once. At ≤640px it is the screen: no radius, no border, and the toaster lifts above its footer.
- **Closing is a prop, not a habit.** `onDismiss` is what Escape and the backdrop call. Pass `null` and both go inert, so only a footer button closes the dialog: use it while a save is in flight and for any step whose content would be lost on close. Focus starts on the first focusable (or `initialFocus`), Tab stays inside, and on close it returns to the opener, or to `returnFocus` when the action removed the opener.
- **Footer.** Buttons in DOM order, start to end. A `.ui-dialog__spacer` pushes what follows it to the end: Cancel + the primary action there, any secondary action (a destructive one, a Copy) before the spacer.
- **Refusals.** The `error` slot is a rose box (`--rose-light` fill, `--rose-mid` border, `--rose-text`) at the top of the body, announced as `role="alert"`. It carries the server's refusal of the whole record; a message about one field still goes under that field. After a refused save, refocus the dialog box (`ref`), since the disabled button dropped focus to `<body>`.
- **Fields.** `.ui-field` is label over control, one column, `--space-4` between fields; the label is 0.8125rem/600 in `--text`. Inside a dialog every control is one height, 2.5rem (44px at ≤768px), with a **Border Input** edge, whichever admin class it wears: the tenant picker is filter-sized elsewhere and would otherwise sit shorter than the text input beside it.

### Secret shown once (API keys)

The pattern for anything the server reveals exactly once: a key, a token, a signing secret. `#/admin/api-keys` (2026-10-07, `features/admin/components/apiKeys/`, the "API KEYS" section of `styles/pages/admin.css`). set the pattern. References: Stripe API keys, Resend's create-key modal, OpenAI "Save your key". The secret never appears on the page, only in the dialog that created it.

- **Status line on a list page.** The settings-page status line works above an admin table too. A white strip (`--card-bg`, hairline, `--radius-md`, `--shadow-xs`) states what is live in one bold sentence beside a tabular meta line (when the last call arrived); the dot is emerald when calls are arriving, neutral when idle or unknown. When nothing is live it turns amber and offers the next step as an amber-outlined pill (`--amber-mid` border on card-bg, `--amber-text`, 32px). Here the pill opens the create dialog rather than moving focus to a field, because the answer is a dialog. The value the page exists to hand out (the endpoint) sits at the strip's end in mono, after a mono `POST` method tag, with an icon Copy.
- **Create is two steps in one dialog.** Step one is the form: business unit, name, and the fixed scope shown as a mono chip, not offered as a choice. Its fields are **stacked, not the two-up grid** of the record dialog: tenant labels (BU · host) are long and would truncate in half a column. On success the same dialog becomes "Save your …": an amber callout (full `--amber-mid` border, `--amber-light` fill, AlertTriangle icon, never a side stripe) saying it will not be shown again; the secret in a **readonly mono field that selects itself on focus**, with a labelled Copy beside it; then a handoff block, hairline above, listing what the receiving team needs (endpoint, header, body shape) as label/value pairs, each value in mono with its own icon Copy. One footer action before the spacer, **Copy setup**, puts all of it on the clipboard in one go. Only **Done** closes this step (`onDismiss={null}`). Focus lands on the secret. No success toast: the reveal is the confirmation.
- **Revoke shows what stops before it asks.** A summary box (`--gray-50`, hairline) lists name, prefix, business unit and last use. If the key was used in the last 24h, an amber "still in use" callout says so, with the time. The reason is optional. The confirm is `btn-danger`; on success focus goes to the table card (made focusable), since the row's own Revoke button is gone. In the table, Revoke is a quiet ghost in `--text-2` that turns rose (`--rose-light`, `--rose-mid`, `--rose-text`) only on hover or focus, so a list of keys is not a column of red outlines. A revoked row steps back by ink, per §6.
- **Copy button.** `CopyButton` (`features/admin/components/`): a labelled outline button, or a 2rem icon square (44px on touch) that sits on a line of mono without raising it. On copy the icon becomes a check with an emerald edge for 1.4s and a live region says "Copied"; a refused clipboard is a toast.
- **URLs wrap at slashes only.** `UrlText` puts a `<wbr>` after each `/`, so a long endpoint breaks between path segments, never inside one. What is copied is unchanged.
- **Tenant type-ahead.** `TenantSearch` wraps `TenantSelector` with a lucide Search icon (14px, `--text-3`) and hides the datalist triangle, which ignores the theme and draws black in dark mode. Use it wherever the tenant picker is a search box.

---

## 6. Do's and Don'ts

### Do:
- **Do** use IBM Plex Mono for every financial amount, account code, document number, and date value. Mono signals data the user must verify.
- **Do** give every interactive element a focus-visible ring: `outline: 2.5px solid var(--primary)` with `outline-offset: 2px`. WCAG AA requires it, and users tab between fields in the accounting workflow.
- **Do** reference CSS custom properties for every color. `var(--primary)` not `oklch(0.4714 0.1794 258.7)` in component code. Dark mode depends on this contract.
- **Do** use the 44px minimum tap target for all buttons on mobile (`min-height: 44px` at `max-width: 768px`).
- **Do** apply `@media (prefers-reduced-motion: reduce)` for every animation. The global rule in `base.css` covers existing animations. Any new `transition` or `animation` must respect it too.
- **Do** apply `text-wrap: balance` on headings (h1–h3) and `text-wrap: pretty` on modal messages and card descriptions to prevent orphan words.
- **Do** treat the step wizard as the primary navigation metaphor. Users are always in a step, and the current step is always visible. New screens must fit into the wizard, not bypass it.
- **Do** verify Ink Tertiary (`oklch(0.56 0.016 258.7)`) against its background on every new surface. It passes AA on white with little margin, so anything smaller than 14px or lighter than 500 weight needs a darker ink value.
- **Do** include all five button states in every new button variant: default, hover, focus-visible, active (scale 0.97), and disabled (0.42–0.55 opacity, no shadow, no pointer cursor).
- **Do** use the full `'Inter', 'IBM Plex Sans Thai'` stack (not just Inter) on every text element that may contain Thai script: vendor names, GL labels, invoice descriptions, bank names.
- **Do** build a new settings screen on the Settings pages pattern (§5): status line, two-column sections, summary-row lists, one save bar that pins only while there is something to save.

### Don't:
- **Don't** add `background-clip: text` with a gradient background. Gradient text is prohibited. Use a single solid color, and emphasize with weight or size.
- **Don't** use `border-left` or `border-right` greater than 1px as a colored accent stripe on cards, alerts, or list items. The existing toast component uses this pattern (`border-left: 4px solid var(--emerald)`). That is a legacy issue, not a template to follow. New alert components use full-border + background-tint instead.
- **Don't** use `backdrop-filter: blur` on cards, panel surfaces, or inline UI elements. It is reserved for the three blurred surfaces in the system: app-header, modal overlays, and the OCR loading overlay.
- **Don't** introduce a display font. Inter handles all hierarchy. Use no serif, no script, and no variable font with dramatic weight extremes. Product UI typography gets its contrast from weight within one family.
- **Don't** add a flash AI SaaS aesthetic: no hero-metric big-number layouts, no gradient accents on decorative elements, no celebration animations for the standard upload-to-submit flow.
- **Don't** use Carmen Blue on more than 15% of a given screen surface. If every border, divider, and label uses the brand color, it no longer signals action and becomes noise.
- **Don't** use a modal where an inline confirmation or a toast would work. Reserve modals for destructive or irreversible operations (overwrite, session expiry, quota exceeded) and for inputs that need deliberate entry.
- **Don't** hardcode `#1e293b`, `rgba(255,255,255,0.9)`, or any raw hex/rgba in new component code. These appear in the legacy CSS; future additions must reference tokens. The dark-mode contract breaks on raw values.
- **Don't** ship a new workflow screen without empty states. Every table, data column, and result area must render something useful before data arrives: a skeleton, or an empty state that explains the next step.
- **Don't** animate layout properties (`width`, `height`, `top`, `left`, `padding`). Animate `transform` and `opacity` only. Every entrance in this system uses `translateY` + `opacity` (fadeUp, fadeDown, modalScaleIn). Match this pattern.
- **Don't** dim a disabled or switched-off record with `opacity` on its text. It drops body text under AA (measured 2.3:1 on the bank-rule list). Step it back with a lighter ink token instead, and keep its switch at full strength.
- **Don't** use the `.home-modules-title` uppercase tracked eyebrow pattern on interior screens. "Select Module" on the home page is a one-time deliberate use of that pattern. It is not a reusable section-label template.

---

## 7. Showcase Layer (marketing surfaces only)

The core system is product-register and deliberately restrained (§1). The **pricing/marketing surface** (`/pricing`, the "ระบบ AI ช่วยงานบัญชี" feature section) is the one place that needs to *sell* the AI, so it gets a **narrow, sanctioned exception**, the "showcase layer." It hosts the three feature infographics (Credit Card, AP Invoice, GL Suggestion) ported from the design mock and adjusted to fit the system.

**What the showcase layer permits (and nothing more):**
- **Richer elevation** via `--showcase-shadow` and a larger `--showcase-radius` (20px) on the feature cards, which stay light.
- **Soft accent header washes**: a feature card header may use a light gradient wash built from the feature accent via `color-mix` (e.g. `linear-gradient(135deg, color-mix(in srgb, var(--flow) 14%, var(--card-bg)), var(--card-bg))`). The accent (`--flow`) maps to the existing palette: blue=`--primary`, emerald=`--emerald`, teal=`--teal`.
- **Story motion**: the input→process→output pipeline may animate as a staged reveal (auto-played when scrolled into view), longer than core UI (`--showcase-dur` ≈ 380ms). It conveys the *flow*, which is the section's whole point. This is the documented exception to "motion conveys state, not atmosphere."

**The showcase layer still obeys the core rules — these are NOT relaxed:**
- **No dark fills / banners.** All surfaces stay light; dark bands read as stray dark-mode among the light plan cards. Use wash, accent, elevation, and motion for expression, never a dark surface.
- **No gradient text, no hero-metric template, no glassmorphism.**
- **WCAG AA everywhere.** Accent-as-foreground uses the AA, theme-aware `--flow-strong` tier; the light `--flow` token is for tints/glows/1px borders only. Filled chips that carry white text must use a dark-enough surface, not a light pastel.
- **Tokens only**, no raw hex. `prefers-reduced-motion: reduce` shows the full pipeline with no sequence.

If a future surface is *not* marketing (any authenticated task screen), it does **not** get the showcase layer and stays on the core system.
