# Repository documentation

- Keep `README.md` focused on users installing, running, configuring, and
  troubleshooting the app. Prefer short instructions and common settings;
  link to detailed references instead of expanding implementation explanations.
- Read the relevant sections of `docs/DEVELOPMENT.md` when changing tracking,
  metadata/provider behavior, persistence, rendering, hardware integration, or
  the shared-core/front-end boundary.
- Maintain developer rationale, architecture, detailed behavioral contracts,
  testing instructions, and current maintenance commands in `docs/DEVELOPMENT.md`.
  Omit development history and one-off repairs.
- When behavior changes, update the relevant developer reference and any affected
  user instructions. Keep examples and links accurate; do not append a record
  of each development task to the README. Preserve useful context by moving it
  to the developer reference rather than deleting it.
- `feederboard.example.yaml` is the full configuration example; the README
  highlights common settings rather than duplicating every field. Add a brief
  parameter comment to the YAML example whenever a user setting is introduced.
