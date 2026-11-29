# PressPlayAnime Media Studio v0.7.5

## Admin dashboard styling alignment

- Refined the Media Studio desktop interface to follow the actual PressPlayAnime streaming Admin and Business Portal dashboard design system from the attached site source.
- Matched the site's near-black background, emerald primary accent, lime highlight, subtle green borders, muted foreground colors, DM Sans body typography, Bebas Neue display headings, and Orbitron eyebrow labels.
- Changed the desktop navigation from a full-bleed rail to a compact rounded, bordered dashboard sidebar, with Workspace, Delivery, and System navigation groups mirroring the site's grouped admin navigation.
- Restyled the Overview hero as a quieter dashboard welcome panel and aligned panels, quick links, form fields, status badges, notifications, and buttons with the site's dark card treatment.
- Preserved all page IDs, navigation data attributes, encoder and upload controls, settings behavior, native Windows Explorer picker, and the v0.7.4 application icon.
- Synced the UI files into the embedded launcher payload so the rebuilt Windows executable uses the same theme as the editable source.

## Build

Run `Build-Windows-EXE.bat` on Windows to rebuild both executable layers. The output version is 0.7.5.
