# Changelog

## 0.1.0 · Preview

- Consolidates selective USB transfer, resumable TAR verification, staged
  reconstruction, reversible Windows filename mapping, supplementary backup,
  explicit verified cleanup, and a read-only restoration plan.
- Adds NUL-framed inventory, strict checks for planned member types and sizes,
  device selection, local integrity manifests, and an opt-in small-file
  command budget. Keeps camera media in scope by default.
- Preserves access to legacy version-2 plans and relocated TARs. Includes Windows
  regression tests, an operator guide, and a downloadable manual.
- The [prototype case study](docs/benchmarks.md) covers 405 processed archives,
  51,191 reconstructed files and approximately 6.20 GiB across the original and
  supplementary runs. The [validation matrix](docs/validation.md) separates
  that device evidence from the public code's synthetic tests.
