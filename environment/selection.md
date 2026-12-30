# Application Selection

The candidate pool contains 16 applications and 18 application units. APP2CLI
evaluates nine native desktop applications, corresponding to 11 application
units across six domains.

- Chrome, Obsidian, and Zoom are excluded because their core source is not
  available for the required analysis.
- Zotero and draw.io are excluded because they use web technologies.
- RenderDoc is excluded because its configuration requires x86_64 Linux rather
  than the aarch64 environment.
- CloudCompare is excluded because its Qt5 database tree does not expose
  entities through AT-SPI, and fallback selection is not reliable enough for
  reproducible GUI execution.
