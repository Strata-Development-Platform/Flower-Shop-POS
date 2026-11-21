# Seasonal florist login screen

The Warm Florist Workshop design uses a centered evergreen glass sign-in panel over a locally bundled photograph-style shop background. The shop location, wooden counters, brick walls, and lighting stay recognizable as its flower displays change with the calendar. The form, password visibility control, and attribution remain consistent.

In **Administration → Settings → Login screen**, choose automatic rotation, any fixed theme, a northern/southern seasonal calendar, or **Seasons only** to disable US holiday dates. Preview links open the complete login screen without changing saved settings. Administrators can preview while signed in.

Automatic rotation uses the **main location's display time zone**, then its configured timeclock zone, falling back to the POS's standard time zone. One pre-login appearance applies across the installation because a staff location has not yet been selected.

| Theme | Automatic window in the US calendar |
| --- | --- |
| Valentine's Day | February 1–14 inclusive |
| Mother's Day | Fourteen days before the second Sunday in May through that Sunday |
| Thanksgiving | November 1 through the fourth Thursday in November |
| Christmas | The day after Thanksgiving through December 31 |
| Spring | March–May in the northern hemisphere |
| Summer | June–August in the northern hemisphere |
| Autumn | September–November in the northern hemisphere |
| Winter | December–February in the northern hemisphere |

Holiday windows take priority over seasons. Southern hemisphere seasons shift by six months. Movable holiday dates are calculated for each year. Outside these windows, the seasonal theme returns. Holiday dates currently follow US conventions; choose Seasons only or a fixed theme where those dates do not apply.

An open, visible login page checks for a new theme every five minutes and when it becomes visible again. Only the background changes; entered credentials are not cleared or resubmitted. Preview pages stay fixed. A failed appearance request never prevents form submission. The ordinary server-side form still works with JavaScript disabled.

All photographs are bundled WebP assets, approximately 300–362 KB each. Only the selected background is preloaded; there are no external image or font requests. The original workshop remains available as a fixed theme. The clean distribution includes the images, template, stylesheet, script, and calendar module.

## Examples

The evergreen login panel is the same for each of these backgrounds. Preview the complete screen through the Login screen settings panel.

| Spring | Summer |
| --- | --- |
| ![Spring](../app/static/login-themes/spring.webp) | ![Summer](../app/static/login-themes/summer.webp) |

| Autumn | Winter |
| --- | --- |
| ![Autumn](../app/static/login-themes/autumn.webp) | ![Winter](../app/static/login-themes/winter.webp) |

| Valentine's Day | Mother's Day |
| --- | --- |
| ![Valentine's Day](../app/static/login-themes/valentines.webp) | ![Mother's Day](../app/static/login-themes/mothers-day.webp) |

| Thanksgiving | Christmas |
| --- | --- |
| ![Thanksgiving](../app/static/login-themes/thanksgiving.webp) | ![Christmas](../app/static/login-themes/christmas.webp) |

## Artwork provenance and reproduction brief

The backgrounds were created using the built-in image generation tool from the Warm Florist Workshop concept selected by the user. They contain no embedded login form, words, logo, or credit text. The application renders those as accessible HTML.

Shared prompt: “Create a seasonal variation of this exact florist shop interior photograph. Keep the recognizable location, perspective, rich wooden counters, brick walls, flower cooler on the right, ribbons on the left, and warm pendant lighting. Change only floral merchandise and tasteful seasonal decor. Keep the center aisle softly focused and relatively calm for a centered evergreen login panel. Full-bleed landscape 16:9 photographic background only. No interface, text, labels, logo, border, or watermark.”

Theme briefs: spring tulips, daffodils and lilacs; summer sunflowers and zinnias; autumn burgundy dahlias and copper foliage; winter white roses, amaryllis and evergreens without Christmas ornaments; Valentine's red/blush roses and a floral heart; Mother's Day pink peonies and pastel arrangements; Thanksgiving harvest flowers, wheat and small pumpkins; Christmas poinsettias, amaryllis, garlands, gold ornaments and warm white lights. The approved PNG outputs were encoded as WebP without changing their compositions.
