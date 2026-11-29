# PressPlayAnime Media Studio v0.6.8

## Fixes
- Fixed the Series dropdown change handler to call the existing season/episode rendering function. In v0.6.7 the handler referenced a nonexistent function name, so selecting a series raised a JavaScript error and left the Season and Episode dropdowns disabled.
- Applied the fix to both the editable web interface and the embedded Windows launcher payload.
- Added a regression test that checks the series selector is bound to the implemented renderer.
