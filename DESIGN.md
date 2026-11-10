# Claude Pool interface

Desktop and laptop dashboard. Approved direction: option 3, official HeroUI CRM reference (https://template-crm.heroui.pro/), adapted to account operations and usage analytics using free components. No paid template source is included.

Use neutral dark surfaces (#0c0c0d page, #1b1b1e panels, #242427 secondary), #ededf0 primary text, #aaaab3 secondary text, #303034 borders, and restrained lavender accents. Semantic status colors supplement text. System sans typography; tabular numerals for usage measurements. Lucide icons share a consistent stroke.

Compact geometry: 224px sidebar (204px at laptop width), 48px top bar, 24px main inset (20px at laptop width), 16px panel insets, 12–16px gaps, 8px panels, 32px small controls. HeroUI provides forms, dialogs, selects, meters, chips, and tables. Recharts is loaded lazily.

Overview prioritizes active routing, current account quotas, and brief history. Accounts contains management. Usage analytics contains the model timeline, model totals, daily activity, token composition, quota trends, and recent switches. Switch history contains recorded changes. The period selector affects historical activity, not live account quotas.

Missing provider readings stay explicit. Local activity is combined across accounts. Cache reads count repeatedly; estimated API prices are not subscription bills. Preserve these distinctions in every new chart.

Verify desktop widths 1280px and 1440px plus the normal desktop window. Mobile is outside the requested scope. Review keyboard focus, form labels, loading/empty/error states and tables with real account/model names. Historical reports/UI-AUDIT.md predates React and must not be used as validation of this version.
