# Product design system and frontend architecture

This is a design specification, not a claim that screens have been implemented. Each project's UI_SPEC.md defines its actual workflow and navigation. Build the form/table/detail that the task requires before adding aggregate charts.

## Visual language

Use a system sans-serif stack (`Segoe UI`, system-ui, sans-serif), with a monospace face only for IDs, code and aligned numerical details. Body text is 14–16 px, labels 13–14 px, page headings 24–28 px and line height about 1.5. Use a spacing scale of 4, 8, 12, 16, 24, 32 and 48 px. Radii are 4–8 px; shadows only identify overlays. Borders and alignment establish hierarchy. No animated counters, gradient hero backgrounds, spinning decorative charts or invented “AI confidence” indicators.

| Token | Initial value | Intended role |
|---|---|---|
| Canvas | #F8FAFC | Workspace background |
| Surface | #FFFFFF | Table/form/dialog background |
| Text | #0F172A | Main text |
| Muted text | #475569 | Secondary descriptions |
| Border | #CBD5E1 | Controls and separators |
| Primary | #1D4ED8 | Main action and focus |
| Success text | #166534 | Confirmed success with icon/label |
| Warning text | #92400E | Review needed with explanation |
| Danger text | #B91C1C | Failed/destructive state with explanation |

These are starting tokens. Verify final foreground/background pairs, including hover/focus/disabled states. Target WCAG AA text contrast (normally 4.5:1; qualifying large text 3:1), visible keyboard focus and accessible names. Use labels and icons in addition to colors. A 44 px comfortable touch target is the design preference; do not misstate it as the universal WCAG minimum. Respect reduced motion. Prefer no animation except short functional transitions that preserve context.

## Layout and navigation

Desktop: restrained 216–240 px sidebar, page header with title and primary action, then workflow content. Broad analytical tables may use an intentionally horizontally scrollable region with a visible label; avoid horizontal overflow of the whole page. At tablet width collapse navigation; on phones use a compact header and accessible menu, preserve the main action and convert nonessential columns to expandable labeled details. Test at 390, 768 and 1440 px, plus keyboard and browser zoom.

Product homes differ: OpsLedger opens the request queue; CommerceIQ opens datasets and latest publication state; Sentinel opens assets/batches requiring attention; EvidenceOS opens collections/investigations. A landing dashboard with twelve generic cards is not the default. No chart appears unless its metric has a definition, data source, time range, denominator and useful decision.

## Component system

Implement Button, Field, Select/Combobox, Textarea, Table, FilterBar, Pagination, Dialog, Drawer, StatusBadge, ErrorSummary, EmptyState, JobProgress, Timeline, NotificationList and ChartFrame. Reuse accessible primitives such as Radix only where they improve keyboard/ARIA behavior; native elements are preferred when sufficient. Use CSS variables or restrained utility CSS, not four unrelated theme systems. Use lucide-react or another one-license icon set consistently.

Every reusable async component has idle/loading/success/empty/error/forbidden/stale or disconnected states as relevant. Skeletons represent layout while a query is pending; they never contain invented values. Progress bars use actual known totals; otherwise use an indeterminate state with stage text. Toasts supplement durable inline status; errors must remain discoverable after a toast disappears. Keep input after recoverable validation failures, show field-specific messages and focus the error summary after submission.

## React/TypeScript architecture

Use strict TypeScript, Vite, React Router and TanStack Query. Organize by feature, with a small shared component library. Generate or maintain typed clients from the validated implemented OpenAPI, and contract-test differences. Do not generate from the planning contract and assume the server matches. Validation in React Hook Form/Zod improves feedback; the backend revalidates every request.

Server state belongs in query caches keyed by tenant and resource revision. Filters belong in URL parameters. Local draft state belongs in the form/component. Avoid a global store for everything. Clear authorized caches on logout or tenant switch. A single tenant EventSource invalidates the relevant queries or appends idempotent events; it never becomes the source of truth for persisted state. Render from the server's job status after reconnect.

Use route-level code splitting for heavy charts, document viewers and signal plots. Cap rendered rows and downsample chart display only, preserving raw data and statistics. A download action retrieves authorized artifacts; it does not leak storage keys. All displayed uploaded text is escaped/sanitized. No `dangerouslySetInnerHTML` with untrusted documents.

## Interaction rules

An available control must do real work. If a feature is out of scope, remove its control rather than ship a fake button. Destructive actions state the exact object and consequences. Critical writes show the version/payload being confirmed and handle 409 conflict explicitly. Persist long-running work on the server and allow safe navigation away. Browser refresh must not lose a started job. Handle session expiry mid-flow and restored connectivity without duplicating a mutation.

Charts include titles, units, time range, sample size, legend, useful tooltip and an accessible data table or downloadable values. Missing values stay missing. A forecast distinguishes observed versus forecast periods and labels intervals by method. A cluster label is an analyst interpretation, not objective customer truth. An anomaly score is not failure probability. A retrieved citation opens the exact stored section/version that supported it.

## Verification

Use React Testing Library/Vitest for behavior, Playwright for complete server-backed journeys and axe-core for detectable accessibility problems. Include real upload, create/update, role denial, conflict, job failure/retry, refresh, mobile navigation and keyboard-only paths. Use screenshots to inspect spacing/overflow/state quality; screenshot presence alone cannot count as functional acceptance. Record test browser version, viewport, commit and actual results. Manually inspect focus order, screen-reader names for custom controls, chart alternatives and zoom. Do not claim complete WCAG certification from an automated scan.
