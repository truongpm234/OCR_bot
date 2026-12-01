## Label logo

The label prints this logo small in the **top-left corner**, beside the `THẺ THIẾT BỊ` header.

| Property | Value |
|---|---|
| File name | `logo.png` (exact) |
| Format | PNG; a transparent background looks best on the white card |
| Colour | any; the card is usually printed on a mono laser printer, so the logo appears greyscale |
| Height | scaled automatically to ~16 % of the QR box height |
| Override path | set `LABEL_LOGO_PATH=/absolute/path/to/file.png` |
| Resize ratio | set `LABEL_LOGO_HEIGHT_RATIO=0.16` (fraction of the QR box height) |

The aspect ratio is always preserved and the image is converted to RGBA before pasting, so both a
transparent PNG and an opaque JPEG work.

## Behaviour when the file is missing

Nothing breaks. `_load_logo()` returns `None`, the label renders without a logo, and the header
simply starts at the left margin — the same layout as before the logo existed. A save never fails
over decoration.

If `LABEL_LOGO_PATH` is set but points at a missing or unreadable file, **no logo is drawn** — the
explicit setting is authoritative, and silently drawing a different mark would be worse than none.

## Sharp print

Aim for at least **300 px of height** so the logo stays crisp at 300 DPI (the default QR is 354 px
tall, so a 300 px logo is used almost unscaled).

