# Kent-AI UI Design System & Patterns

Kent-AI uses a calm, warm-paper clinical repertory interface centered on readability, typographic hierarchy, and zero chrome duplication.

## 1. Core Principles

- **One Status:** Model availability renders in a single compact header indicator (`render_header()` in [header.py](file:///d:/Research%20Project/kent-ai/src/dashboard/views/header.py)) — dot + `"Local model ready"`, with model name, latency, and `MIND · 4,933` scope inside its hover tooltip/`aria-label`. No sidebar or chat status duplicates.
- **One Progress:** Case completeness renders in a single location: the Case Snapshot header (`n of 7 captured` in [case_snapshot.py](file:///d:/Research%20Project/kent-ai/src/dashboard/components/case_snapshot.py)). Missing dimensions appear only in the helper caption directly beneath the `Continue to Review` button.
- **One Primary Action:** Each screen uses a single filled accent button (`type="primary"`) for the forward clinical action (`+ New Case` in sidebar, `Continue to Review` in intake snapshot, `Run Repertorization Analysis` in review, `View Clinical Report` in analysis). Context bar actions (`Patient info`, `Save`) and secondary controls remain `type="secondary"`.
- **Single Central Stylesheet:** All CSS rules live in [theme.css](file:///d:/Research%20Project/kent-ai/src/dashboard/theme.css) (injected once via [styles.py](file:///d:/Research%20Project/kent-ai/src/dashboard/styles.py)), paired with `.streamlit/config.toml` and [tokens.py](file:///d:/Research%20Project/kent-ai/src/dashboard/tokens.py). Never use inline `style=` attributes or hardcoded hex colors in Python views.

## 2. Design Tokens (`src/dashboard/tokens.py`)

All UI pairs meet or exceed WCAG AA contrast (`≥ 4.5:1`), including disabled steps, muted captions, and amber warnings.

| Token | Light (Warm Paper Default) | Dark (`Settings → Theme` / `#kent-theme-dark`) | Purpose |
| :--- | :--- | :--- | :--- |
| `--bg` | `#FAF8F4` | `#14181C` | App canvas |
| `--surface` | `#FFFFFF` | `#1B2026` | Elevated card / message surface |
| `--surface-muted` | `#F3F0EA` | `#232931` | Sidebar, recessed prompt, secondary chips |
| `--border` | `#E4DFD5` | `#323A45` | Subtle 1px dividers |
| `--text` | `#1F2328` | `#ECEFF4` | Primary body copy |
| `--text-muted` | `#5F6670` | `#9CA6B2` | Muted labels, timestamps, breadcrumb ancestors |
| `--accent` | `#1F6F6B` | `#4DB6AC` | Active indicator, primary CTA, Grade 2 italics |
| `--accent-hover` | `#185956` | `#64C5BC` | Primary button hover |
| `--accent-soft` | `#E3F0EE` | `#1A2F2E` | Active segmented control, captured chip, span highlight |
| `--warning` / `--warning-text` | `#A8641B` / `#965715` | `#E09F5A` | Draft status & missing-dimension warnings (`≥ 5.2:1` on paper) |
| `--danger` | `#A23B3B` | `#E07A7A` | Eliminatory flags & negated badges |

## 3. Typography, Type Scale & Shape

- **Font Families:**
  - Headings (`h1`–`h3`, `.kent-page-title`, `.kent-section-title`, `.rubric-path-leaf`, `.remedy-name-lg`): **Newsreader / Source Serif 4** (`--font-serif`).
  - UI & Body: **Inter** (`--font-sans`).
  - Monospace (`--font-mono`): Reserved **strictly** for Case IDs (`.case-id`), rubric codes (`.rubric-code`), score point tallies (`.breakdown-pts`), and Kent page citations (`.page-ref`).
- **Fixed Type Scale:** `12px` (`--text-xs`), `14px` (`--text-sm`), `16px` (`--text-base`), `20px` (`--text-lg`), `28px` (`--text-xl`).
- **Spacing Scale:** `4px` (`--sp-1`), `8px` (`--sp-2`), `12px` (`--sp-3`), `16px` (`--sp-4`), `24px` (`--sp-6`), `32px` (`--sp-8`).
- **Shape:** Maximum 2 border radii (`6px` `--radius-control` for buttons/inputs/pills, `10px` `--radius-card` for cards/messages/tables) and 1 subtle card shadow (`--shadow-card`). Zero neon glows or gradients.

## 4. Domain & Component Patterns

- **Horizontal Text Stepper (`case_bar.py`):** Four plain text steps (`Intake → Review → Analysis → Report`) with separated muted descriptors underneath, active underline + accent label, `:material/check:` for completed steps, and WCAG AA contrast on disabled upcoming steps.
- **7-Row Case Snapshot (`case_snapshot.py`):** Compact canonical checklist (`Mental/Emotional`, `Location`, `Sensation`, `Worse from`, `Better from`, `Concomitants`, `Time pattern`). Empty rows show a hollow Lucide circle (`circle`); captured rows show `check_circle`, extracted values on line 2, and an `Edit` popover with a `Highlight in chat` action.
- **Classical Repertory Results (`totality_grid.py`, `rubric_tree.py`, `step3_analysis.py`, `step4_report.py`):**
  - Printed repertory remedy grades: **Grade 3 = Bold** (`.grade-3`), *Grade 2 = Italic* (`.grade-2`), Grade 1 = Regular (`.grade-1`), paired with a legend.
  - Every matched rubric displays muted breadcrumb ancestors, monospace `#rubric_id`, and computed Kent source page provenance (`Kent p. <n>` via `get_rubric_page_label`).
  - Remedy rankings combine a comparative summary table with expandable **Score breakdown** sections listing contributing rubrics, provenance, and grades.
- **Developer Controls (`Settings → Developer` / `?dev=1`):** Dialogue persona (`Speaking as: Patient / Practitioner`), extraction engine selector, Ollama telemetry, and raw developer IDs live inside Settings (`Developer` expander, auto-expanded when `?dev=1`).
- **Icons (`icons.py`):** Neutral Lucide strokes encoded cleanly via Base64 data URIs with theme-aware token colors; zero sparkle/AI icons or decorative emojis.
