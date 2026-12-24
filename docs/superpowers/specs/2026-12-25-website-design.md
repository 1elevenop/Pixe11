# Pixe11 website: design

Approved 2026-12-25.

**Goal.** Someone with an Android phone and a Windows PC sees what Pixe11 does, trusts it and downloads both apps.

**Not in scope.** Accounts, analytics, cookies, a backend, a blog, a custom domain.

**Approach.** One static page (HTML, CSS, a little JavaScript) in `site/public/`, hosted on AWS Amplify.
Next.js or Astro would add a build step that one page does not need. GitHub Pages can host the same files later.

**Page.** Headline and downloads; one picture that changes with each film look; the PC app; privacy and USB;
setup in four steps; downloads and requirements.

**Rules.**
- Colours come from `PALETTES`, type is Geist. Midnight or Light follows the visitor's device.
- Cobalt is for the main download button and the selected look only.
- Download links use GitHub's `releases/latest/download`, so a release needs no site change.
- Look pictures come from the app's own `LookProcessor`: `site/tools/render_looks.py`. Run it again when looks change.
- The mascot is the blue One Pixel character, not the older bunny. `site/tools/cut_mascot.py` cuts it out and
  `site/tools/shoot_app.py` takes the app pictures. Sources: `logo-dna/pixe11/Assets`.
- `og:image` in `index.html` holds the full site address. Change it when the address changes.

**Deploy.** From `site/`: `aws amplifygen3 deploy --prebuilt public --profile eleven` (preview). Production is
https://pixe11.amplify.app: add `--env production`, only with the owner's yes.
