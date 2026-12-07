# SimpleChat 1.0 architecture diagram source

`architecture.html` is the source of the README's architecture diagram
(`docs/images/simplechat-1-0-architecture-*.png`). Open it in a browser to see the light
version, or add `?theme=dark` for the dark one.

- `icons/` holds the service icons, cut from the earlier `docs/images/architecture.png`
  by `crop_icons.py`.
- `logo-lightmode.png` and `logo-darkmode.png` are copies of the logos in `docs/images/`.

To render the PNGs after an edit, use headless Microsoft Edge from this folder. Run it at a
device scale factor of 1 for the plain file and 2 for the `-2x` file:

```powershell
msedge --headless=new --hide-scrollbars --force-device-scale-factor=1 --allow-file-access-from-files --window-size=1800,1190 --screenshot=architecture-light.png "file:///<full path>/architecture.html?theme=light"
```
