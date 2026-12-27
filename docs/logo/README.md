# App icon

Source drawings. The PNGs are rendered from these at the exact size, square and without rounded corners (the phone rounds them).

| Source | PNG |
|---|---|
| `icon.svg` | `app/static/icons/icon-512.png`, `icon-192.png`, `apple-touch-icon.png` (180), `favicon-32.png`, and `ios/App/Assets.xcassets/AppIcon.appiconset/icon-1024.png` (no transparency allowed) |
| `icon-maskable.svg` | `app/static/icons/icon-maskable-512.png`: smaller drawing, because Android cuts off the edges |
| `badge.svg` | `app/static/icons/badge-96.png`: white on transparent, because Android only uses the shape |
