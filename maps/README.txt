Apex Dash NAV - PlanetFab terrain map backgrounds
=================================================

Drop equirectangular map images of planets/moons into this folder (sc-dash\maps\).
When the NAV tab knows which body you are on, the 2D NAV map on the Edge and the
Kindle draws the matching terrain behind the grid, ship, POIs and target line.
With no image for that body the plain dark grid is used, exactly as before.

Where the images come from
--------------------------
PlanetFab (https://gitlab.com/LordSkippy/PlanetFab) renders maps from YOUR OWN
Star Citizen installation (Data.p4k). Apex Dash does not ship any game imagery.

  1. Install PlanetFab as its README describes (Python 3.11, GPU with Direct3D 12).
  2. Export with the EQUIRECTANGULAR projection (the default Eckert IV maps are
     oval and are ignored by Dash):

       .venv\Scripts\python -m planetfab export stanton pyro nyx --projection equirectangular --layers color_shaded --out globes

     or in the PlanetFab window: Projection = Equirectangular, tick a colour layer.
  3. Leave the default longitude layout (0 deg in the middle, -180..180 left to
     right). Do NOT use --raw-longitude, or the map will be shifted by 180 deg.
  4. Copy the PNGs into this folder. Sub-folders are fine (PlanetFab writes one
     folder per body), Dash searches recursively.

File names Dash recognises (case, spaces, hyphens and underscores don't matter)
  cellin.png, Daymar_color.png, cellin_hillshade.png, microtech_color_shaded.png
  stanton2a_cellin_8192x4096_color_shaded.png          (PlanetFab folder-per-body)
  stanton_crusader_daymar_color.png                    (PlanetFab --layout system)
  pyro_iii.png / bloom.png, nyx_i.png, pyro_i.png ...
If several images match one body, Dash prefers a plain <body>.png, then _color,
then _color_shaded / _hillshade. Height, normal, ocean, clouds and other data
layers, and _eckert4 / _equalearth / _disc maps, are ignored.
Formats: .png, .jpg, .jpeg, .webp.

Images are served only from this folder (/api/nav/map/<body>); the list of found
maps is at /api/nav/maps. Newly added files are picked up without restarting.
