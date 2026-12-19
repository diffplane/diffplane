# Brand assets

> **Superseded.** The current logo set is the blue brand kit in `docs/brand/`
> (navy #123072, sky #4DB5F7, orange gate #FF542B), copied into `web/` as `icon.svg`,
> `icon-dark.svg`, `favicon.svg`, `logo.svg`, `logo-dark.svg` and `icon.png`.
> `gen.py` below produces the previous violet-to-cyan design; do not run it over `web/`.

`gen.py` generates the Diffplane logo set: two stacked isometric planes, the
check cut out of the top one, violet -> blue -> cyan gradients. The wordmark is
Space Grotesk 600 as outlines (`diff.d`, `plane.d`).

    python3 scripts/brand/gen.py /tmp/brand
    rsvg-convert -w 512 /tmp/brand/icon-tile.svg -o web/icon.png
    rsvg-convert -w 512 /tmp/brand/avatar.svg   -o docs/images/diffplane-avatar.png

Outputs: `icon.svg` / `icon-dark.svg` (transparent mark), `favicon.svg` (dark
tile, heavier check for 16 px), `logo.svg` / `logo-dark.svg` (horizontal
lockup), `icon-tile.svg` (app/touch icon), `avatar.svg` (GitHub avatar with
ring), `logo-stacked-dark.svg` (mark above wordmark).
