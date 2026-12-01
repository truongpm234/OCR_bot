# Bundled fonts

`OpenSans-Regular.ttf` and `OpenSans-Bold.ttf` are used to draw the printable
equipment label produced by `bot/services/label_service.py`.

## Why fonts are bundled instead of using a system font

Pillow's built-in bitmap font (`ImageFont.load_default()`) has no Vietnamese
glyphs: "Đ", "ư", "ở" render as blank boxes or lose their diacritics. The label
also has to look identical on the operator's Windows machine and on the Linux
container that Render runs, and Windows fonts (Arial, Segoe UI, Calibri) cannot
be redistributed. So the font ships with the repository.

## Licence

Open Sans is licensed under the **Apache License, Version 2.0**.

    Copyright 2020 The Open Sans Project Authors
    (https://github.com/googlefonts/opensans)

    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at

        http://www.apache.org/licenses/LICENSE-2.0

The Apache-2.0 licence permits redistribution and commercial use, and requires
only that this notice and the licence reference are kept with the files.

## Replacing the font

Any TrueType font with Vietnamese coverage works. Drop the file here and point
`LABEL_FONT_PATH` / `LABEL_FONT_BOLD_PATH` at it (see `.env.example`). If the
files are missing the label still renders, using the first usable system font,
and finally Pillow's default font with a warning logged.
