# Product

## Register

product

## Users

Thai accounting staff at companies using Carmen Cloud ERP. They open this tool during their normal work shift to process a backlog of credit card statements and vendor invoices. These documents used to need manual keying into Carmen Cloud. The users are task-focused workers, not power users exploring the product. They want to finish the upload, confirm the data looks right, and move on. Thai-language content (vendor names, GL labels, invoice text) is common.

## Product Purpose

Carmen AI Automation extracts structured accounting data from scanned documents (credit card statements, AP invoices) using an LLM vision model, lets users review and correct the output, then posts journal entries directly to Carmen Cloud GL. It removes a repetitive, error-prone manual data-entry step from the accounting workflow. Success: the user uploads a document, reviews the data in under two minutes, and the entry posts to Carmen with no re-keying.

## Brand Personality

Precise, calm, reliable. The tool handles real money and real GL entries, so users must be able to trust that what they see is what gets posted. The personality comes from precision and clarity, with no decoration or delight mechanics. Treat it as a professional instrument: every element serves the task.

## Anti-references

- Not a flashy AI SaaS product: no gradient text, no hero metrics, no celebration animations for routine actions.
- Not an enterprise legacy app: no thick borders, no beige surfaces, no Sage/Oracle-era chrome.
- Not a data-analytics dashboard. It is task-first, not insight-first, with no chart-heavy layouts or drill-down complexity.
- Not Notion itself. Notion's blank-slate openness would feel ambiguous here, and this tool has a defined workflow with clear steps and explicit states.

## Design Principles

1. **The workflow is the UI.** Every screen belongs to a step in the document-processing flow. Navigation, panels, and feedback exist to move the user through that flow, not to add new screens or decorative moments.
2. **Precision signals trust.** Financial data must be visually exact: monospaced numbers, aligned columns, explicit success and error states. Ambiguity in a data-review screen costs real money.
3. **Calm density.** Information is dense by necessity (line items, GL codes, amounts). The interface should recede: low-contrast backgrounds, restrained color, and whitespace that groups rather than decorates.
4. **Language parity.** Thai text (Sarabun) must feel as considered as English (Inter). Font sizes, line heights, and truncation behaviors must account for Thai script in all contexts.
5. **State is always legible.** Users need to see at a glance which step they are on, what needs their attention, and what is already confirmed. Design status indicators, step progress, and error states as primary elements.

## Accessibility & Inclusion

WCAG 2.1 AA throughout. All body text ≥ 4.5:1 contrast against its background; large text and interactive elements ≥ 3:1. Reduced-motion support is implemented (`@media (prefers-reduced-motion: reduce)` in base.css). Keep it on all new animations. The UI is bilingual Thai and English: Sarabun loads for Thai, Inter for Latin. Dark mode is fully supported.
